"""Fuzzing what the web player (services/web_player.py, web_play.py,
web_lists.py) reads from outside (tests/fuzz_util.py): a browser's
Accept-Language (i18n.language_of), the signing headers of its requests
(core/phone_remote.check_signed), a picture's signed address
(picture_query, picture_signed, the door's ``_fresh``), a pairing request's
body (core/server_pair.read_request), a request's JSON body, a list's query
(web_lists.query) and a channel's first bytes as they are read for its plan
(web_play._ts_plan), and a browser asking to watch (services/web_asks.py:
its User-Agent, its request and code; the asks' list as an admin computer
and dopeiptvctl read it). Each says "not one" with the error it documents, or
gives values of their type and in range - never another exception, a hang
or a RecursionError."""
from __future__ import annotations

import json
import random
import secrets
import time

from dopeiptv import ctl, i18n
from dopeiptv.core import phone_remote
from dopeiptv.core import server_admin as sadm
from dopeiptv.core import server_pair as sp
from dopeiptv.core.ts_analysis import Analyzer
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_transcode as st
from dopeiptv.services import web_asks, web_lists, web_play, web_player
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
            assert plan.audio in ("", "aac", "copy") and (plan.video or plan.audio)
            # As it is only when the stream names a sound every browser plays.
            if plan.audio == "copy":
                seen = Analyzer()
                seen.feed(data)
                assert {c for c, k in seen.streams() if k == "audio"} & web_play.CAN
        return plan
    fz.fuzz("web-ts-plan", target, make, seeds=[(GEN, 1), (b"", 2), (b"\x47" * 4000, 3)])


# -- a browser asking to watch -------------------------------------------------------------------

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
LABELS = {n for _k, n in web_asks.BROWSERS} | {n for _k, n in web_asks.SYSTEMS}


def test_fuzz_what_a_browser_says_it_is():
    def target(agent: str) -> str:
        got = web_asks.browser_label(agent)
        assert all(part in LABELS for part in got.split(" · ") if got), got
        return got
    fz.fuzz("web-agent", target,
            lambda rng: fz.mutate_text(rng, UA, tokens=("Chrome/", "Edg/", "Tizen", "\x00",
                                                        "\u202e", "·", "<b>")),
            seeds=[UA, "", "x" * 100_000, "Firefox/" * 5000])


def test_fuzz_a_waiting_browser_s_request_and_an_answer_s_code():
    """What a browser sends as its request and what an admin sends as a
    code: a Look of a known state, a yes or no - never another's grant."""
    asks = web_asks.WebAsks()
    mine, code = asks.ask("192.168.1.20", UA)

    def target(arg: tuple) -> object:
        request, who, code_, profile = arg
        look = asks.wait(request, who)
        assert look.state in (web_asks.WAITING, web_asks.DENIED, web_asks.GONE,
                              web_asks.ALLOWED)
        assert look.granted is None or (request == mine and who == "192.168.1.20")
        assert asks.cancel(request, who) in (True, False)
        assert asks.decide(code_, False, profile) in (True, False)
        return look

    def make(rng: random.Random) -> tuple:
        request = fz.mutate_text(rng, mine, tokens=("-", "_", "=", "\x00", "A" * 40))
        who = rng.choice(("192.168.1.20", "192.168.1.21", "", "::1"))
        return (request if rng.random() < 0.9 else fz.odd_value(rng), who,
                fz.mutate_text(rng, code) if rng.random() < 0.9 else fz.odd_value(rng),
                rng.choice(("", "k1d5a0b1", "../x", "a" * 70)))
    fz.fuzz("web-ask", target, make, seeds=[("", "", "", ""), (None, "x", None, "")])


def test_fuzz_the_asks_as_an_admin_computer_and_dopeiptvctl_read_them():
    good = {"items": [{"code": "7K3F", "from": "192.168.1.20", "seconds": 90,
                       "browser": "Firefox · Linux"}],
            "profiles": [{"id": "k1d5a0b1", "name": "Lisa"}],
            "web": ["http://192.168.1.20:3675/web/"]}

    def target(doc: object) -> tuple:
        got = sadm.read_web_asks(doc)
        assert len(got.items) <= sadm.ASKS_MAX and len(got.profiles) <= sadm.PROFILES_MAX
        for a in got.items:
            assert 0 <= a.seconds <= 3600 and isinstance(a.browser, str)
        rows = ctl.web_requests(doc)
        assert len(rows) <= 8 and all(isinstance(x, str) for r in rows for x in r)
        return got, rows
    fz.fuzz("web-asks-read", target, lambda rng: fz.mutate_json(rng, good),
            seeds=[good, None, [], {"items": [good] * 50}])
