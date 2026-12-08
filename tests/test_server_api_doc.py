"""docs/design/server-api.md held to the code: the pairing's test vectors
(7.2) are what core/server_pair.py makes - every line of the block - and the
numbers the doc gives a client to build on (ETag, a logo's caching, the
connections' and sessions' idle times, the events' keep-alive, the query's
bounds) are the code's own. Another implementation - the Apple apps', a
script's - checks itself on the doc; this keeps the doc right."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from dopeiptv.core import server_pair as sp

DOC = Path(__file__).resolve().parent.parent / "docs" / "design" / "server-api.md"
MARK = "<!-- vectors: pairing v1 -->"
NAMES = {"code", "code_ascii", "sid", "F_of", "F", "F_b64url", "seed", "k_device", "k_server",
         "device", "device_sha256", "n_d", "n_d_b64", "p_d", "p_d_b64", "device_id", "n_s",
         "n_s_b64", "p_s", "p_s_b64", "device2", "device2_utf8", "device2_sha256", "p_d2",
         "p_d2_b64"}


def _doc() -> str:
    return DOC.read_text(encoding="utf-8")


def _vectors() -> dict[str, str]:
    text = _doc()
    assert text.count(MARK) == 1
    block = text.split(MARK, 1)[1]
    assert block.lstrip().startswith("```text\n")
    block = block.lstrip()[len("```text\n"):].split("\n```", 1)[0]
    out: dict[str, str] = {}
    for line in block.splitlines():
        m = re.fullmatch(r"(\w+) +=  ?(.+)", line)
        assert m, line
        assert m.group(1) not in out, m.group(1)
        out[m.group(1)] = m.group(2)
    return out


def test_every_vector_in_the_doc_is_what_the_code_makes():
    v = _vectors()
    assert set(v) == NAMES
    sid = bytes.fromhex(v["sid"])
    assert len(sid) == 16
    assert sp.raw_code(v["code"]) == v["code_ascii"]
    f = hashlib.sha256(v["F_of"].encode("ascii")).digest()
    assert v["F"] == f.hex() and v["F_b64url"] == sp.b64url(f)
    seed = hashlib.pbkdf2_hmac("sha256", v["code_ascii"].encode("ascii"), sp.SALT + sid,
                               sp.ROUNDS, 32)
    assert v["seed"] == seed.hex()
    k_device, k_server = sp.keys(v["code"], sid)
    assert (v["k_device"], v["k_server"]) == (k_device.hex(), k_server.hex())
    device = json.loads(v["device"])
    assert sp.canonical(device).decode("utf-8") == v["device"], "written canonical"
    assert v["device_sha256"] == hashlib.sha256(sp.canonical(device)).hexdigest()
    n_d, n_s = bytes.fromhex(v["n_d"]), bytes.fromhex(v["n_s"])
    assert n_d == bytes(range(32)) and n_s == bytes(range(32, 64))
    assert (v["n_d_b64"], v["n_s_b64"]) == (sp.b64(n_d), sp.b64(n_s))
    p_d = sp.device_proof(k_device, f, sid, n_d, device)
    assert (v["p_d"], v["p_d_b64"]) == (p_d.hex(), sp.b64(p_d))
    p_s = sp.server_proof(k_server, f, sid, n_d, n_s, v["device_id"])
    assert (v["p_s"], v["p_s_b64"]) == (p_s.hex(), sp.b64(p_s))
    device2 = json.loads(v["device2"])
    raw2 = sp.canonical(device2)
    assert raw2.decode("utf-8") == v["device2"] and raw2.hex() == v["device2_utf8"]
    assert v["device2_sha256"] == hashlib.sha256(raw2).hexdigest()
    p_d2 = sp.device_proof(k_device, f, sid, n_d, device2)
    assert (v["p_d2"], v["p_d2_b64"]) == (p_d2.hex(), sp.b64(p_d2))
    # A device's own side checks out on them too.
    body, k_srv, nonce = sp.device_request(v["code"], sid, f, device, nonce=n_d)
    assert body == {"nonce": v["n_d_b64"], "device": device, "proof": v["p_d_b64"]}
    assert sp.answer_ok(k_srv, f, sid, nonce, {"device_id": v["device_id"],
                                               "nonce": v["n_s_b64"], "proof": v["p_s_b64"]})
    assert sp.read_request(body) == (n_d, device, p_d)


def test_the_doc_s_request_example_is_the_vectors_body():
    v = _vectors()
    text = _doc().split(MARK, 1)[1]
    example = text.split("So the request for `device` is", 1)[1].split("```json\n", 1)[1]
    body = json.loads(example.split("\n```", 1)[0])
    assert body == {"nonce": v["n_d_b64"], "device": json.loads(v["device"]),
                    "proof": v["p_d_b64"]}


@pytest.mark.parametrize("change", [
    lambda t: t.rstrip("="),                                   # no padding
    lambda t: t.replace("+", "-").replace("/", "_"),           # the URL-safe alphabet
    lambda t: t[:20] + "\n" + t[20:],                          # a line break
    lambda t: " " + t,
])
def test_the_body_s_base64_is_the_padded_standard_one_and_nothing_else(change):
    v = _vectors()
    for name in ("n_d_b64", "p_d_b64", "p_s_b64"):
        assert len(v[name]) == 44 and len(sp.unb64(v[name], 32)) == 32
    tried = change(v["p_s_b64"])               # has both + and /
    assert tried != v["p_s_b64"]
    with pytest.raises(sp.PairError):
        sp.unb64(tried, 32)


def test_the_numbers_a_client_builds_on_are_the_code_s():
    from dopeiptv.services import server_api as sa
    from dopeiptv.services import server_events as se
    from dopeiptv.services import server_lineup as sl
    from dopeiptv.services import server_sessions as ss
    text = " ".join(_doc().split())
    for said in (f"`IDLE_S` ({int(sa.IDLE_S)} s)", f"`ANSWER_S` ({int(sa.ANSWER_S)} s)",
                 f"handshake has {int(sa.HANDSHAKE_S)} s",
                 "`SESSION_IDLE_S`, said as the session's `expires_idle`",
                 f"`DIRECT_IDLE_S` ({int(ss.DIRECT_IDLE_S)} s, its `expires_idle`)",
                 f"(`KEEPALIVE_S`; events are looked at every {int(se.LOOK_S)}",
                 f"for {int(se.KEEPALIVE_S)} seconds",
                 f"cut to {sa.VALUE_MAX} characters", f"at most {sa.QUERY_FIELDS} names",
                 f"at most {sa.QUERY_MAX} characters as sent",
                 f"At most {sl.GUIDE_CHANNELS} ids", f"at most {sl.GUIDE_PROGRAMMES} each",
                 "`Cache-Control: private, max-age=86400`",
                 "the first 32 hex digits of SHA-256 of the body"):
        assert said in text, said
    assert ss.SESSION_IDLE_S == 30 and "no reader for 30 seconds" in text
    assert sa.WHOLE_FIELDS == frozenset({"streams"}) and "all but `streams`" in text
    assert sl.GUIDE_SPAN_S == 24 * 3600 and "at most 24 hours on" in text
    assert sl.FRESH_S == 7 * 86400 and "seven days old" in text
    assert se.WRITE_S == ss.WRITE_S == 30 and "does not take for 30 s" in text
    src = Path(sl.__file__).read_text(encoding="utf-8")
    assert '"Cache-Control": "private, max-age=86400", "ETag": tag' in src
    assert "a strong\n  `ETag` of its bytes" in _doc() and "no `ETag`" not in _doc()
    api_src = Path(sa.__file__).read_text(encoding="utf-8")
    assert "hashlib.sha256(body).hexdigest()[:32]" in api_src
    assert 'asked.split(",")[:16]' in api_src and "among at most 16" in text
