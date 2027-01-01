"""The test vectors of docs/SYNC_PROTOCOL.md (docs/sync-vectors.json),
recomputed with the app's own code: the sync code's slot, key and
credential, a sealed copy byte for byte, the merge, a copy's freshness, the
pair code's values and its package, the entry ids and a source's
fingerprint, the canonical JSON a tie is decided by, and the M3U channel
ids the document's proposal builds on. A second implementation (the Apple
apps) is written from the document and checked against the file; this
test fails the moment the file and the code disagree.

The one value that depends on the machine rather than the code is the
deflate output: zlib builds may compress the same text differently. The
file keeps the compressed bytes that were sealed; the test checks that
seal() compresses exactly the canonical JSON at level 6 and that those
bytes inflate to it, and seals them with the vector's nonce.

After an intended change of the protocol (and of the document with it):
``python3 -m tests.test_sync_vectors --write`` writes the file again from
the inputs it holds."""
from __future__ import annotations

import hashlib
import json
import sys
import types
import zlib
from pathlib import Path
from typing import Any

import pytest

from dopeiptv.core import chacha20poly1305 as aead
from dopeiptv.core import m3u_ids, sync, sync_devices, sync_pair

ROOT = Path(__file__).resolve().parent.parent
VECTORS = ROOT / "docs" / "sync-vectors.json"
DOC = ROOT / "docs" / "SYNC_PROTOCOL.md"


def _load() -> dict[str, Any]:
    return json.loads(VECTORS.read_text(encoding="utf-8"))


def _fixed(nonce: bytes) -> types.SimpleNamespace:
    """A stand-in for the secrets module whose random bytes are *nonce*."""
    return types.SimpleNamespace(token_bytes=lambda n: nonce[:n])


# -- what each vector's outputs are, from its inputs --------------------------------------

def constants() -> dict[str, Any]:
    return {
        "sync_endpoint": sync.ENDPOINT, "pair_endpoint": sync_pair.ENDPOINT,
        "auth_header": sync.AUTH_HEADER, "sync_salt": sync._SALT.decode(),
        "sync_aad": sync._AAD.decode(), "format": sync.FORMAT,
        "max_blob": sync.MAX_BLOB, "max_plain": sync._MAX_PLAIN,
        "categories": list(sync.CATEGORIES), "default_categories": list(sync.DEFAULT_CATS),
        "tomb_days": sync.TOMB_DAYS, "stale_days": sync.STALE_DAYS,
        "refresh_days": sync.REFRESH_DAYS, "epoch": sync._EPOCH,
        "max_history": sync.MAX_HISTORY, "max_resume": sync.MAX_RESUME,
        "meta_category": sync._META, "counter_entry": sync._COUNTER, "saved_entry": sync._SAVED,
        "global_fp": sync.GLOBAL_FP, "profile_entry": sync.PROFILE_ENTRY,
        "held_keys": sorted(sync.HELD_KEYS),
        "devices_category": sync_devices.CATEGORY, "devices_again": sync_devices.AGAIN_S,
        "devices_recent": sync_devices.RECENT_S, "devices_name_max": sync_devices.NAME_MAX,
        "devices_version_max": sync_devices.VERSION_MAX, "devices_shown": sync_devices.SHOWN_MAX,
        "devices_kinds": list(sync_devices.KINDS), "devices_platforms": list(sync_devices.PLATFORMS),
        "pair_salt": sync_pair._SALT.decode(), "pair_aad": sync_pair._AAD.decode(),
        "pair_format": sync_pair.FORMAT, "pair_blob_len": sync_pair.BLOB_LEN,
        "pair_ttl": sync_pair.TTL, "pair_alphabet": sync_pair.ALPHABET,
        "pair_code_len": sync_pair.CODE_LEN, "pair_stretch": sync_pair.STRETCH,
    }


def sync_code(v: dict) -> dict:
    raw = bytes.fromhex(v["raw_hex"])
    slot, key = sync.derive(raw)
    auth = sync.auth_of(raw)
    return {"code": sync.format_code(raw), "slot": slot, "key_hex": key.hex(),
            "auth": auth, "auth_sha256": hashlib.sha256(auth.encode("ascii")).hexdigest()}


def parsed_sync(v: dict) -> dict:
    raw = sync.parse_code(v["typed"])
    return {"raw_hex": raw.hex() if raw is not None else None}


def hkdf(v: dict) -> dict:
    return {"okm_hex": sync.hkdf(bytes.fromhex(v["ikm_hex"]), bytes.fromhex(v["salt_hex"]),
                                 bytes.fromhex(v["info_hex"]), v["length"]).hex()}


def aead_rfc(v: dict) -> dict:
    out = aead.encrypt(bytes.fromhex(v["key_hex"]), bytes.fromhex(v["nonce_hex"]),
                       v["plaintext"].encode("ascii"), bytes.fromhex(v["aad_hex"]))
    return {"ciphertext_hex": out[:-16].hex(), "tag_hex": out[-16:].hex()}


def canonical(v: dict) -> dict:
    return {"canonical": sync._canon(v["value"])}


def entry_id(v: dict) -> dict:
    return {"id": sync._eid(*v["parts"])}


def source_fp(v: dict) -> dict:
    return {"fp": sync.source_fp(v["playlist"])}


def settings_entry(v: dict) -> dict:
    return {"id": sync.entry_of(v["key"], v["platform"])}


def setting_of(v: dict) -> dict:
    return {"setting": sync.setting_of(v["id"], v["platform"])}


def sealed(v: dict) -> dict:
    """With the machine's own zlib: what --write keeps."""
    key, nonce = bytes.fromhex(v["key_hex"]), bytes.fromhex(v["nonce_hex"])
    canon = sync._canon(v["doc"])
    real = sync.secrets
    sync.secrets = _fixed(nonce)            # type: ignore[assignment]
    try:
        blob = sync.seal(key, v["doc"])
    finally:
        sync.secrets = real
    return {"canonical": canon, "compressed_hex": zlib.compress(canon.encode("utf-8"), 6).hex(),
            "sealed_hex": blob.hex(), "unsealed": sync.unseal(key, blob)}


def refused(v: dict) -> dict:
    try:
        sync.unseal(bytes.fromhex(v["key_hex"]), bytes.fromhex(v["blob_hex"]))
    except sync.SyncError as e:
        return {"error": e.kind}
    return {"error": None}


def merged(v: dict) -> dict:
    return {"merged": sync.merge(v["a"], v["b"])}


def fresh(v: dict) -> dict:
    saved = sync.saved_at(v["doc"])
    return {"counter": sync.counter(v["doc"]), "saved_at": saved,
            "age_days": sync.age_days(saved, v["now"]), "stale": sync.is_stale(saved, v["now"])}


def pair_code(v: dict) -> dict:
    shown = sync_pair.parse_code(v["code"])
    assert shown is not None
    slot, key, auth = sync_pair.derive(shown)
    stretched = hashlib.pbkdf2_hmac("sha256", shown.replace("-", "").encode("ascii"),
                                    sync_pair._SALT, sync_pair.STRETCH, 32)
    return {"shown": shown, "stretched_hex": stretched.hex(), "slot": slot,
            "key_hex": key.hex(), "auth": auth,
            "auth_sha256": hashlib.sha256(auth.encode("ascii")).hexdigest()}


def parsed_pair(v: dict) -> dict:
    return {"shown": sync_pair.parse_code(v["typed"]), "kind": sync_pair.code_kind(v["typed"])}


def package(v: dict) -> dict:
    key, nonce = bytes.fromhex(v["key_hex"]), bytes.fromhex(v["nonce_hex"])
    real = sync_pair.secrets
    sync_pair.secrets = _fixed(nonce)       # type: ignore[assignment]
    try:
        blob = sync_pair.seal(key, v["slot"], bytes.fromhex(v["sync_raw_hex"]))
    finally:
        sync_pair.secrets = real
    return {"package_hex": blob.hex()}


def m3u(v: dict) -> dict:
    keys = [m3u_ids.channel_key(t, n) for t, n in v["channels"]]
    return {"keys": keys, "ids": m3u_ids.stable_ids(keys)}


def devices_write(v: dict) -> dict:
    ident, put = sync_devices.write(v["entries"], v["id"], v["value"], v["now"], v["fresh_id"])
    return {"id": ident, "put": put}


def devices_leave(v: dict) -> dict:
    return {"put": sync_devices.leave(v["entries"], v["id"], v["now"])}


def devices_read(v: dict) -> dict:
    return {"devices": [{"id": d.ident, "n": d.name, "k": d.kind, "p": d.platform,
                         "a": d.version, "days": d.days, "own": d.own}
                        for d in sync_devices.read(v["entries"], v["own"], v["now"])]}


#: Each section of the file and how its outputs are made from its inputs.
SECTIONS = {
    "sync_code": sync_code, "sync_code_parsing": parsed_sync, "hkdf_sha256": hkdf,
    "chacha20_poly1305": aead_rfc, "canonical_json": canonical, "entry_ids": entry_id,
    "source_fp": source_fp, "settings_entries": settings_entry, "setting_of": setting_of,
    "seal": sealed, "unseal_refusals": refused, "merge": merged, "freshness": fresh,
    "pair_code": pair_code, "pair_code_parsing": parsed_pair, "pair_package": package,
    "m3u_channel_ids": m3u, "devices_write": devices_write, "devices_leave": devices_leave,
    "devices_read": devices_read,
}


# -- the tests ------------------------------------------------------------------------------

def test_the_document_names_the_file() -> None:
    assert VECTORS.name in DOC.read_text(encoding="utf-8")


def test_constants_are_the_code_s() -> None:
    assert _load()["constants"] == constants()


@pytest.mark.parametrize("section", sorted(set(SECTIONS) - {"seal"}))
def test_vectors(section: str) -> None:
    vectors = _load()[section]
    assert vectors, section
    make = SECTIONS[section]
    for v in vectors:
        got = make(v["in"])
        assert got == v["out"], (section, v.get("about"), got)


def test_seal_byte_for_byte(monkeypatch: pytest.MonkeyPatch) -> None:
    vectors = _load()["seal"]
    assert vectors
    for v in vectors:
        inp, out = v["in"], v["out"]
        key, nonce = bytes.fromhex(inp["key_hex"]), bytes.fromhex(inp["nonce_hex"])
        canon = sync._canon(inp["doc"])
        assert canon == out["canonical"]
        compressed = bytes.fromhex(out["compressed_hex"])
        assert zlib.decompress(compressed) == canon.encode("utf-8")

        def compress(data: bytes, level: int, *, _c: bytes = compressed,
                     _want: bytes = canon.encode("utf-8")) -> bytes:
            assert data == _want and level == 6
            return _c

        with monkeypatch.context() as m:
            m.setattr(sync, "zlib", types.SimpleNamespace(compress=compress))
            m.setattr(sync, "secrets", _fixed(nonce))
            blob = sync.seal(key, inp["doc"])
        assert blob.hex() == out["sealed_hex"], v.get("about")
        assert blob[1:13] == nonce
        assert aead.decrypt(key, blob[1:13], blob[13:], sync._AAD + blob[:1]) == compressed
        assert sync.unseal(key, blob) == out["unsealed"]


def test_merge_is_the_same_either_way() -> None:
    for v in _load()["merge"]:
        assert sync.merge(v["in"]["b"], v["in"]["a"]) == v["out"]["merged"], v.get("about")


def test_what_a_device_writes_wins_the_merge() -> None:
    """Every write beats the entry it replaces, here and after a merge."""
    for section in ("devices_write", "devices_leave"):
        for v in _load()[section]:
            old = {"v": 1, "c": {"devices": v["in"]["entries"]}}
            new = {"v": 1, "c": {"devices": v["out"]["put"]}}
            both = sync.merge(old, new)["c"]["devices"]
            assert both == {**v["in"]["entries"], **v["out"]["put"]}, v["about"]


def test_at_most_fifty_devices_are_shown() -> None:
    entries = {f"{i:016x}": {"t": 1000 + i, "v": {}} for i in range(80)}
    shown = sync_devices.read(entries, f"{0:016x}", 5000)
    assert len(shown) == sync_devices.SHOWN_MAX and shown[0].own
    assert shown[1].ident == f"{79:016x}"


def test_the_package_opens() -> None:
    codes = {v["in"]["code"]: v["out"] for v in _load()["pair_code"]}
    for v in _load()["pair_package"]:
        inp = v["in"]
        blob = bytes.fromhex(v["out"]["package_hex"])
        assert len(blob) == sync_pair.BLOB_LEN
        key = bytes.fromhex(inp["key_hex"])
        assert sync_pair.unseal(key, inp["slot"], blob).hex() == inp["sync_raw_hex"]
        assert any(c["key_hex"] == inp["key_hex"] and c["slot"] == inp["slot"]
                   for c in codes.values())
        with pytest.raises(sync.SyncError):
            sync_pair.unseal(key, "0" * 64, blob)


# -- writing the file again -----------------------------------------------------------------

def write() -> None:
    data = _load()
    data["constants"] = constants()
    for section, make in SECTIONS.items():
        for v in data[section]:
            v["out"] = make(v["in"])
    VECTORS.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        write()
    else:
        print(__doc__)
