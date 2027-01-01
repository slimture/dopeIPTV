"""The home server's paired devices (core/server_devices.py) and pairing by
a code (core/server_pair.py): tokens kept as their hashes, scopes, the
stored list read as from outside, one code at a time, the proofs bound to
the key, and the test vectors of AGENTS.md rule 9."""
from __future__ import annotations

import base64
import hashlib
import json

import pytest

from dopeiptv.core import server_devices as sd
from dopeiptv.core import server_pair as sp
from dopeiptv.core.log import redact_text

SID = bytes.fromhex("3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6")
FAST = 1000          # PBKDF2 rounds where a test needs no vector


class FakeSettings:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.syncs = 0

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):  # noqa: N802
        self.values[key] = value

    def remove(self, key):
        self.values.pop(key, None)

    def sync(self):
        self.syncs += 1


class Clock:
    def __init__(self, t=1_767_225_600.0):
        self.t = t

    def __call__(self):
        return self.t


# -- tokens and scopes ---------------------------------------------------------------------

def test_a_token_is_48_characters_with_its_prefix_and_kept_only_as_its_hash():
    tokens = {sd.new_token() for _ in range(50)}
    assert len(tokens) == 50
    for t in tokens:
        assert len(t) == 48 and t.startswith("dpt1_") and sd.token_form(t)
        raw = base64.urlsafe_b64decode(t[5:] + "=")
        assert len(raw) == 32
    t = next(iter(tokens))
    assert sd.token_hash(t) == hashlib.sha256(t.encode()).hexdigest()
    for bad in ("", "dpt1_", "dpt2_" + t[5:], t + "x", t[:-1], " " + t, None, 5):
        assert not sd.token_form(bad)


def test_scopes_climb_watch_record_admin_and_metrics_and_xtream_open_nothing_else():
    assert sd.allows(["admin"], "watch") and sd.allows(["admin"], "record")
    assert sd.allows(["record"], "watch") and not sd.allows(["record"], "admin")
    assert not sd.allows(["watch"], "record")
    assert not sd.allows(["metrics"], "watch") and sd.allows(["metrics"], "metrics")
    assert not sd.allows(["xtream"], "watch") and not sd.allows(["admin"], "metrics")
    assert not sd.allows([], "watch") and not sd.allows("admin", "watch")
    assert sd.clean_scopes(["admin", "watch", "root", 5, "watch"]) == ("watch", "admin")


def test_a_name_is_kept_plain_and_short():
    assert sd.clean_name("Living‮ room\x1b[31m TV\n\t ") == "Living room[31m TV"
    assert sd.clean_name("x" * 500) == "x" * sd.NAME_MAX
    assert sd.clean_name("​ ", "Device") == "Device"
    assert sd.clean_name(None, "D") == "D" and sd.clean_name(42) == ""
    assert sd.clean_kind("Apple-TV") == "apple-tv" and sd.clean_kind("toaster") == "other"


# -- the store -----------------------------------------------------------------------------

def test_a_device_paired_is_found_by_its_token_and_its_token_is_never_stored():
    s = FakeSettings()
    store = sd.DeviceStore(s, clock=Clock())
    dev, token = store.add("Living room TV", "apple-tv", ["watch"])
    assert dev.id.startswith("d_") and len(dev.id) == 18
    raw = s.values[sd.K_DEVICES]
    assert token not in raw and sd.token_hash(token) in raw
    assert store.by_token(token) == dev
    assert store.by_token(sd.new_token()) is None and store.by_token("") is None
    assert "token_sha256" not in dev.public() and dev.public()["seen"] == "2026-01-01"
    again = sd.DeviceStore(FakeSettings(dict(s.values)))
    assert again.by_token(token) == dev


def test_revoked_or_replaced_its_old_token_opens_nothing():
    store = sd.DeviceStore(FakeSettings(), clock=Clock())
    a, ta = store.add("A", "phone", ["watch"])
    b, tb = store.add("B", "desktop", ["admin"])
    new = store.new_token_for(a.id)
    assert new and new != ta and store.by_token(ta) is None and store.by_token(new).id == a.id
    assert store.revoke(b.id) == b and store.by_token(tb) is None
    assert store.revoke(b.id) is None and store.new_token_for("d_0000000000000000") is None
    assert [d.id for d in store.devices()] == [a.id]
    store.revoke(a.id)
    assert store.devices() == [] and sd.K_DEVICES not in store.settings.values


def test_a_kids_device_is_never_more_than_watch():
    store = sd.DeviceStore(FakeSettings())
    dev, _t = store.add("Kids' TV", "android-tv", ["admin"], kids=True, profile="k1d5a0b1")
    assert dev.scopes == ("watch",) and dev.kids and not dev.may("record")
    assert dev.profile == "k1d5a0b1" and dev.public()["profile"] == "k1d5a0b1"
    for bad in ("", "../x", "x" * 40):
        with pytest.raises(ValueError):
            store.add("Kids' TV", "android-tv", ["watch"], kids=True, profile=bad)
    grown, _t = store.add("TV", "android-tv", ["watch"], profile="k1d5a0b1")
    assert grown.profile == "", "only a kids device belongs to a profile"
    assert store.get(store.new_token_for(dev.id) and dev.id).profile == "k1d5a0b1"
    stored = json.loads(store.settings.values[sd.K_DEVICES])
    stored[0]["scopes"] = ["admin"]
    assert sd.parse_devices(json.dumps(stored))[0].scopes == ("watch",)
    with pytest.raises(ValueError):
        store.add("x", "phone", ["metrics"], kids=True)
    with pytest.raises(ValueError):
        store.add("x", "phone", [])


def test_the_list_holds_at_most_max_devices():
    store = sd.DeviceStore(FakeSettings())
    for i in range(sd.MAX_DEVICES):
        store.add(f"d{i}", "phone", ["watch"])
    with pytest.raises(sd.Full):
        store.add("one more", "phone", ["watch"])


def test_the_day_last_seen_is_written_once_a_day_at_most():
    clock = Clock()
    s = FakeSettings()
    store = sd.DeviceStore(s, clock=clock)
    dev, _t = store.add("A", "phone", ["watch"])
    n = s.syncs
    store.saw(dev.id)
    assert s.syncs == n, "the same day: nothing written"
    clock.t += 86400
    store.saw(dev.id)
    assert s.syncs == n + 1 and store.get(dev.id).seen == "2026-01-02"


def test_the_stored_list_is_read_as_from_outside():
    good = {"id": "d_7f3a9c2e1b4d5a60", "name": "TV", "kind": "apple-tv", "scopes": ["watch"],
            "kids": False, "token_sha256": "9b" * 32, "created": 1767225600, "seen": "2026-12-06"}
    assert sd.parse_devices(json.dumps([good]))[0].name == "TV"
    for bad in ("", "{}", "[", "null", "[1]", json.dumps([{**good, "id": "x"}]),
                json.dumps([{**good, "token_sha256": "zz"}]), json.dumps([{**good, "scopes": []}]),
                json.dumps([{**good, "scopes": "admin"}]), "[" * 5000 + "]" * 5000,
                "x" * (sd.RAW_MAX + 1)):
        assert sd.parse_devices(bad) == [], bad[:40]
    odd = sd.parse_devices(json.dumps([{**good, "created": "1e999", "seen": "today",
                                        "kind": "toaster", "name": "\x1b" * 9}]))[0]
    assert (odd.created, odd.seen, odd.kind, odd.name) == (0, "", "other", "Device")
    twice = sd.parse_devices(json.dumps([good, good, {**good, "id": "d_" + "1" * 16}]))
    assert len(twice) == 1, "an id or a token once"


# -- pairing -------------------------------------------------------------------------------

def test_the_vectors():
    """Fixed values for one code (AGENTS.md rule 9): another implementation
    of the exchange - the Apple apps', a script's - checks itself on them."""
    code = "K7PQM-2XDH9"
    f = hashlib.sha256(b"the server's SubjectPublicKeyInfo").digest()
    assert f.hex() == "acb9f5e449af40426608f574deb1bb6ae12a32cac0050fb01d214ddb0e77bf22"
    k_device, k_server = sp.keys(code, SID)
    assert k_device.hex() == "40f224f1343a6059b0d772ce83df1082ec72d85fcbef8984ee1d99a58a02efa6"
    assert k_server.hex() == "3d79201146c48cd0ee8276b5ea3d7ac5f6320d832428810512fa0cdd092dadf8"
    assert sp.keys("k7pqm 2xdh9", SID) == (k_device, k_server), "read back as typed"
    device = {"name": "Living room Apple TV", "kind": "apple-tv"}
    assert sp.canonical(device) == b'{"kind":"apple-tv","name":"Living room Apple TV"}'
    n_d, n_s = bytes(range(32)), bytes(range(32, 64))
    p_d = sp.device_proof(k_device, f, SID, n_d, device)
    assert p_d.hex() == "e61b4bf09513363491a52ef20ef8a7c07e5b0249b3632e076145092466ccd8d0"
    p_s = sp.server_proof(k_server, f, SID, n_d, n_s, "d_7f3a9c2e1b4d5a60")
    assert p_s.hex() == "d38dd40a26eb90aafe8e70a1363b12dedbd742a452a7517991af8e0b11eab4a3"
    # The same, written out from the standard library alone.
    seed = hashlib.pbkdf2_hmac("sha256", b"K7PQM2XDH9", sp.SALT + SID, 600_000, 32)
    assert seed.hex() == "a92bfe94e122765acef1d228c2ac92de11cf562a66032e438487e664338ca9c4"


def test_a_code_is_ten_characters_of_the_alphabet_in_two_groups():
    for _ in range(100):
        c = sp.new_code()
        assert len(c) == 11 and c[5] == "-"
        assert all(ch in sp.ALPHABET for ch in c.replace("-", ""))
    for bad in ("", "K7PQM2XDH", "K7PQM2XDH90", "O0I1LK7PQM", None):
        with pytest.raises(sp.PairError):
            sp.raw_code(bad)


def test_the_code_never_reaches_a_log_line():
    code = sp.new_code()
    sp.keys(code, SID, FAST)
    assert code not in redact_text(f"pairing with {code} now")
    assert code.replace("-", "") not in redact_text("code=" + code.replace("-", ""))


def _pair(p: sp.Pairing, code: str, f_device: bytes, f_server: bytes, device=None):
    device = device or {"name": "TV", "kind": "apple-tv"}
    body, k_server, n_d = sp.device_request(code, SID, f_device, device, rounds=FAST)
    n, dev, proof = sp.read_request(json.loads(json.dumps(body)))
    return p.take(f_server, n, dev, proof), k_server, n_d


def test_a_device_that_knows_the_code_pairs_once_and_the_answer_proves_the_server():
    clock = Clock()
    p = sp.Pairing(SID, clock=clock, rounds=FAST)
    offer = p.new(("watch",), kids=False)
    f = hashlib.sha256(b"key").digest()
    (said, got), k_server, n_d = _pair(p, offer.code, f, f)
    assert said == sp.OK and got is offer and p.live() is None
    n_s = bytes(32)
    answer = {"device_id": "d_0123456789abcdef", "nonce": sp.b64(n_s),
              "proof": sp.b64(sp.server_proof(offer.k_server, f, SID, n_d, n_s,
                                              "d_0123456789abcdef"))}
    assert sp.answer_ok(k_server, f, SID, n_d, answer)
    # The code is spent: the same request again opens nothing.
    (said, _), *_ = _pair(p, offer.code, f, f)
    assert said == sp.NONE
    # An answer from a server that did not know the code, or over another key.
    assert not sp.answer_ok(k_server, hashlib.sha256(b"m").digest(), SID, n_d, answer)
    assert not sp.answer_ok(k_server, f, SID, n_d, {**answer, "device_id": "d_x"})
    for bad in (None, {}, {**answer, "proof": "x"}, {**answer, "nonce": sp.b64(b"1")},
                {**answer, "device_id": "d_é"}):
        assert not sp.answer_ok(k_server, f, SID, n_d, bad)


def test_someone_in_between_with_their_own_key_cannot_pair():
    p = sp.Pairing(SID, rounds=FAST)
    offer = p.new(("admin",))
    f_server = hashlib.sha256(b"server key").digest()
    f_between = hashlib.sha256(b"their key").digest()
    (said, _), *_ = _pair(p, offer.code, f_between, f_server)
    assert said == sp.WRONG and p.live() is offer


def test_three_wrong_proofs_end_the_code():
    p = sp.Pairing(SID, rounds=FAST)
    offer = p.new(("watch",))
    f = hashlib.sha256(b"k").digest()
    for i in range(sp.WRONG_MAX):
        wrong = "22222-22222" if offer.code != "22222-22222" else "33333-33333"
        (said, _), *_ = _pair(p, wrong, f, f)
        assert said == sp.WRONG
        assert (p.live() is None) == (i == sp.WRONG_MAX - 1)
    (said, _), *_ = _pair(p, offer.code, f, f)
    assert said == sp.NONE, "gone: the right code no longer opens it"


def test_one_code_at_a_time_and_ten_minutes():
    clock = Clock()
    p = sp.Pairing(SID, clock=clock, rounds=FAST)
    first = p.new(("watch",))
    second = p.new(("record",))
    f = hashlib.sha256(b"k").digest()
    (said, _), *_ = _pair(p, first.code, f, f)
    assert said == sp.WRONG or first.code == second.code
    assert second.left(clock()) == sp.TTL
    clock.t += sp.TTL
    assert p.live() is None
    (said, _), *_ = _pair(p, second.code, f, f)
    assert said == sp.NONE
    p.new(("watch",))
    assert p.end() and not p.end()


def test_a_request_that_does_not_read_is_refused():
    good = {"nonce": sp.b64(bytes(32)), "proof": sp.b64(bytes(32)),
            "device": {"name": "TV", "kind": "phone"}}
    sp.read_request(good)
    for bad in (None, [], {}, {**good, "nonce": sp.b64(bytes(31))},
                {**good, "nonce": sp.b64(bytes(32)) + "="}, {**good, "proof": "!" * 44},
                {**good, "device": "TV"}, {**good, "device": {"name": 5}},
                {**good, "device": {str(i): i for i in range(sp.DEVICE_KEYS_MAX + 1)}},
                {**good, "device": {"name": "x" * (sp.DEVICE_JSON_MAX + 1)}},
                {**good, "nonce": "é" * 44}):
        with pytest.raises(sp.PairError):
            sp.read_request(bad)


def test_the_proof_covers_the_device_as_it_was_sent():
    p = sp.Pairing(SID, rounds=FAST)
    offer = p.new(("watch",))
    f = hashlib.sha256(b"k").digest()
    body, _k, _n = sp.device_request(offer.code, SID, f, {"name": "TV", "kind": "phone"},
                                     rounds=FAST)
    body["device"]["name"] = "Admin's laptop"
    n, dev, proof = sp.read_request(body)
    assert p.take(f, n, dev, proof)[0] == sp.WRONG


# -- the QR (section 7.3) -------------------------------------------------------------------

QR_SID = "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6"
QR_PIN = bytes(range(32))


def test_the_qr_holds_exactly_what_the_design_says():
    """dopeiptv-server:<server id>:<F as base64url>:<code>:<address:port>[,...]
    - no URL scheme a system hands to an app; read back into its parts."""
    text = sp.qr_text(QR_SID, QR_PIN, "k7pqm-2xdh9", [("192.168.1.20", 3676),
                                                     ("fd12:3456::20", 3676)])
    assert text == ("dopeiptv-server:3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6:"
                    "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8:K7PQM2XDH9:"
                    "192.168.1.20:3676,[fd12:3456::20]:3676")
    assert "://" not in text
    got = sp.read_qr(text)
    assert got == sp.QrPairing(QR_SID, QR_PIN, "K7PQM-2XDH9",
                               (("192.168.1.20", 3676), ("fd12:3456::20", 3676)))
    # At most QR_ADDRESSES of them; none is no QR.
    many = [(f"192.168.1.{i}", 3676) for i in range(1, 9)]
    assert len(sp.read_qr(sp.qr_text(QR_SID, QR_PIN, "K7PQM-2XDH9", many)).addresses) == \
        sp.QR_ADDRESSES
    for bad in ([], [("8.8.8.8", 3676)], [("127.0.0.1", 3676)], [("nas.local", 3676)]):
        with pytest.raises(sp.PairError):
            sp.qr_text(QR_SID, QR_PIN, "K7PQM-2XDH9", bad)
    with pytest.raises(sp.PairError):
        sp.qr_text(QR_SID, QR_PIN, "not a code", [("192.168.1.20", 3676)])


def test_a_qr_is_read_as_from_outside():
    good = sp.qr_text(QR_SID, QR_PIN, "K7PQM-2XDH9", [("192.168.1.20", 3676)])
    head, rest = good.split(":", 1)
    pin = sp.b64url(QR_PIN)
    bad = [None, 5, "", good + "x" * sp.QR_TEXT_MAX, "dopeiptv://" + rest,
           "DOPEIPTV-SERVER:" + rest, good.replace(QR_SID, QR_SID.upper()),
           good.replace(QR_SID, QR_SID[:-1]), good.replace(pin, pin + "="),
           good.replace(pin, pin[:-1]), good.replace(pin, pin[:-1] + "B"),
           good.replace(pin, pin.replace("A", "+", 1)),
           good.replace("K7PQM2XDH9", "K7PQM-2XDH9"), good.replace("K7PQM2XDH9", "K7PQM2XDH0"),
           good.replace("K7PQM2XDH9", "k7pqm2xdh9"),
           good.replace("192.168.1.20:3676", "192.168.1.20"),
           good.replace("192.168.1.20:3676", "192.168.1.20:0"),
           good.replace("192.168.1.20:3676", "192.168.1.20:70000"),
           good.replace("192.168.1.20:3676", "192.168.1.20:03676"),
           good.replace("192.168.1.20:3676", "nas.local:3676"),
           good.replace("192.168.1.20:3676", "203.0.113.5:3676"),
           good.replace("192.168.1.20:3676", "127.0.0.1:3676"),
           good.replace("192.168.1.20:3676", "[::1]:3676"),
           good.replace("192.168.1.20:3676", "fd00::1:3676"),
           good.replace("192.168.1.20:3676", "[fd00::1:3676"),
           good.replace("192.168.1.20:3676", "224.0.0.251:3676"),
           good.replace("192.168.1.20:3676", "192.168.1.20:3676,"),
           good + ",192.168.1.21:3676,192.168.1.22:3676,192.168.1.23:3676",
           good.replace("192.168.1.20", "192.168.1.20‏"), good.replace(":", "\n", 1),
           head]
    for text in bad:
        assert sp.read_qr(text) is None, text
    assert sp.read_qr(good.replace("192.168.1.20:3676", "[fe80::1]:3676")) is not None, \
        "a link-local address is at home"


def test_the_devices_paired_before_keep_the_recordings_once_and_new_ones_do_not():
    settings = FakeSettings()
    store = sd.DeviceStore(settings, clock=Clock())
    watch = store.add("TV", "apple-tv", ["watch", "control"])[0].id
    record = store.add("Phone", "phone", ["record"])[0].id
    kid = store.add("Kid", "tablet", ["watch"], True, "k1")[0].id
    browser = store.add_browser("Laptop", False, "", "ab" * 32).id
    login = store.add_login("Kodi")[0].id
    assert store.carry_recordings() == 3
    may = {d.id for d in store.devices() if d.may("recordings")}
    assert may == {watch, record, browser} and not store.get(kid).may("recordings")
    assert store.get(login).scopes == ("xtream",)
    assert store.get(record).public()["scopes"] == ["record"], "told by record itself"
    # Taken away stays taken, and a new device has it only when given.
    store.set_recordings(watch, False)
    new = store.add("New", "phone", ["watch"])[0].id
    again = sd.DeviceStore(settings, clock=Clock())
    assert again.carry_recordings() == 0
    assert not again.get(watch).may("recordings") and not again.get(new).may("recordings")
    # Alone it opens nothing, and a child's record never holds it.
    assert sd.shaped(("recordings",)) == ()
    raw = dict(again.get(kid).stored(), scopes=["watch", "recordings"])
    assert sd.parse_one(raw).scopes == ("watch",)
