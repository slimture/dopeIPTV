"""Fuzzing what the web player (services/web_player.py, web_play.py,
web_lists.py) reads from outside (tests/fuzz_util.py): a browser's
Accept-Language (i18n.language_of), the signing headers of its requests
(core/phone_remote.check_signed), a picture's signed address
(picture_query, picture_signed, the door's ``_fresh``), a pairing request's
body (core/server_pair.read_request), a request's JSON body, a list's query
(web_lists.query) and a channel's first bytes as they are read for its plan
(web_play._ts_plan). Each says "not one" with the error it documents, or
gives values of their type and in range - never another exception, a hang
or a RecursionError."""
from __future__ import annotations

import json
import random
import secrets
import time

from dopeiptv import i18n
from dopeiptv.core import phone_remote
from dopeiptv.core import server_pair as sp
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_transcode as st
from dopeiptv.services import web_lists, web_play, web_player
from tests import fuzz_util as fz
from tests import ts_gen

KEY = "ab" * 32
PATH = "/web/api/channels?limit=60"


def test_fuzz_a_browser_s_languages():
    def target(text: str) -> str:
        got = i18n.language_of(text)
        assert got in i18n.LANGUAGES or got == "en"
        return got
    seed = "sv-SE,sv;q=0.9,en-US;q=0.8,en;q=0.7"
    fz.fuzz("web-language", target,
            lambda rng: fz.mutate_text(rng, seed, tokens=(",", ";", "q=", "-", "*", "zh-Hant")),
            seeds=[seed, "", "*", "pt-BR", "x" * 5000, ",".join(["de"] * 1000)])


def _headers(stamp: str, nonce: str, body: bytes = b"") -> dict[str, str]:
    return {"X-Remote-Time": stamp, "X-Remote-Nonce": nonce,
            "X-Remote-Sign": phone_remote.signature(KEY, "GET", PATH, stamp, nonce, body)}


def test_fuzz_a_signed_request_s_headers():
    nonces = phone_remote.Nonces()
    now = int(time.time() * 1000)

    def target(h: dict) -> str:
        got = phone_remote.check_signed(KEY, "GET", PATH, h, b"", nonces, now_ms=now)
        assert got in ("", "missing", "stale", "bad", "again")
        return got

    def make(rng: random.Random) -> dict:
        h = _headers(str(now), secrets.token_hex(12))
        k = rng.choice(list(h))
        h[k] = fz.mutate_text(rng, h[k], tokens=("0", "-", "f", "\x00", " "))
        if rng.random() < 0.2:
            h.pop(rng.choice(list(h)), None)
        return h
    fz.fuzz("web-signed", target, make,
            seeds=[_headers(str(now), "n" * 16), {}, {"X-Remote-Time": "9" * 400}])


def test_fuzz_a_picture_s_signed_address():
    path = "/web/pic/d_0123456789abcdef/logos/0123456789abcdef0123"
    until = str(int(time.time() * 1000) + 60_000)
    good = f"x={until}&s={phone_remote.signature(KEY, 'GET', path, until, 'picture')}"

    def target(query: str) -> bool:
        q = phone_remote.picture_query(query)
        assert set(q) <= {"x", "s"} and all(len(v) <= 80 for v in q.values())
        fresh = web_player._fresh(q)
        signed = phone_remote.picture_signed(KEY, path, q)
        assert isinstance(fresh, bool) and isinstance(signed, bool)
        assert not signed or fresh, "a signed address is one in its time"
        return signed
    fz.fuzz("web-picture", target,
            lambda rng: fz.mutate_text(rng, good, tokens=("&", "=", "x=", "s=", "%", "9" * 20)),
            seeds=[good, "", "x=&s=", "x=" + "9" * 5000, "&" * 3000])


def test_fuzz_a_pairing_request_s_body():
    body, _k, _n = sp.device_request("7JK3M-PQ29X", bytes(16), sp.F_WEB,
                                     {"kind": "browser", "name": "Firefox · Linux"}, rounds=1)

    def target(data: bytes) -> object:
        n_d, device, proof = sp.read_request(web_player._json_of(data))
        assert len(n_d) == sp.NONCE_LEN and len(proof) == sp.PROOF_LEN and isinstance(device, dict)
        return device
    fz.fuzz("web-pair-body", target, lambda rng: fz.json_body(rng, body),
            allowed=(sp.PairError, web_player.Refused),
            seeds=[json.dumps(body).encode(), b"{}", b"[]", b'{"nonce": null}'])


def test_fuzz_a_request_s_json_body():
    def target(data: bytes) -> object:
        return web_player._json_of(data)
    seed = json.dumps({"what": "live", "source": "p1", "stream": "1", "start": 12.5}).encode()
    fz.fuzz("web-body", target, lambda rng: fz.mutate_bytes(rng, seed),
            allowed=(web_player.Refused,), seeds=[seed, b"", b"[" * 5000, b'{"a":' * 3000])


def test_fuzz_a_list_s_query():
    def target(raw: str) -> dict:
        got = web_lists.query(raw)
        assert isinstance(got, dict) and isinstance(got.get("limit"), str), "422 later for a bad one"
        return got
    seed = "q=heat&source=p1&cursor=abc&limit=60&kind=films"
    fz.fuzz("web-query", target,
            lambda rng: fz.mutate_text(rng, seed, tokens=("&", "=", "%", "%ff", "+", ";")),
            allowed=(sa.ApiError,), seeds=[seed, "", "&&&&", "limit=" + "9" * 400])


def _stream() -> bytes:
    gen = ts_gen.Gen(bitrate=2e6)
    return b"".join(gen.next_packet() for _ in range(400))


GEN = _stream()


def test_fuzz_a_channel_s_first_bytes():
    """A channel's first bytes in any damage, read in chunks as they come:
    a plan of server_transcode's or none yet - never an exception."""
    def make(rng: random.Random) -> tuple[bytes, int]:
        return fz.mutate_ts(rng, GEN, pids=(0x100, 0x101, 0x102, 0x1000, 0x11)), rng.randrange(1 << 30)

    def target(arg: tuple[bytes, int]) -> object:
        data, n = arg
        rng = random.Random(n)
        look = web_play._ts_plan()
        plan = None
        i = 0
        while i < len(data):
            step = rng.choice((1, 188, 1000, 65536))
            got = look(data[i:i + step])
            plan = plan or got
            i += step
        if plan is not None:
            assert isinstance(plan, st.Plan) and plan.video in ("", "copy", "h264")
            assert plan.audio in ("", "aac") and (plan.video or plan.audio)
        return plan
    fz.fuzz("web-ts-plan", target, make, seeds=[(GEN, 1), (b"", 2), (b"\x47" * 4000, 3)])
