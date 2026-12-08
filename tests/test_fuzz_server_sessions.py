"""Fuzzing what watching through the home server reads from outside
(tests/fuzz_util.py): a session asked for (services/server_sessions.read_ask
- any paired device sends it) and the title a direct hold names
(``plain``), the guide's query (services/server_lineup.guide), and a logo's
bytes as a provider or a box serves them (``raster_kind``, ``to_png``); and
on the desktop's side what the server answers it when it watches through
it (core/server_watch.read_holders, read_opened, read_counts).
Each says "not one" with the error it documents, or gives values of their
type and in range - never another exception, a hang or a RecursionError."""
from __future__ import annotations

import json
import random
import unicodedata
from types import SimpleNamespace

import pytest

from dopeiptv.services import server_api as sa
from dopeiptv.services import server_lineup as sl
from dopeiptv.services import server_sessions as ss
from tests import fuzz_util as fz

ASK = {"source": "p1", "stream": "17", "private": False, "replaces": "s_" + "ab" * 10}
DIRECT = {"source": "p1", "direct": True, "private": True, "title": "A film (2021)"}
FILM = {"source": "p1", "film": "1234", "private": False}
EPISODE = {"source": "p1", "series": "10", "episode": "100", "replaces": "s_" + "cd" * 10}
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00"
       b"\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x03\x00\x08\xfc\x02\xfe"
       b"\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82")
GIF = (b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00!\xf9\x04\x01\x00\x00\x00"
       b"\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;")
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"><text>One</text></svg>'


def _kept(text: str) -> bool:
    return all(unicodedata.category(c)[0] not in "CZ" or c == " " for c in text)


def test_fuzz_a_session_asked_for():
    def target(data: bytes) -> object:
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return None
        try:
            got = ss.read_ask(body)
        except sa.ApiError as e:
            assert e.status in (400, 422) and e.code in ("bad_request", "invalid")
            return None
        assert isinstance(got.source, str) and 0 < len(got.source) <= 64
        assert isinstance(got.private, bool) and isinstance(got.direct, bool)
        if got.direct:
            assert got.stream == "" and got.replaces == ""
            assert len(got.title) <= ss.TITLE_MAX and _kept(got.title)
        elif got.film or got.series:
            assert got.stream == "" and got.title == ""
            assert bool(got.film) != bool(got.series) and bool(got.series) == bool(got.episode)
            assert all(ss._TITLE.fullmatch(v) for v in (got.film, got.series, got.episode) if v)
        else:
            assert 0 < len(got.stream) <= 64 and got.title == ""
            assert got.replaces == "" or ss._ID.fullmatch(got.replaces)
        return got

    def make(rng: random.Random) -> bytes:
        base = rng.choice((ASK, DIRECT, FILM, EPISODE))
        if rng.random() < 0.85:
            return fz.json_body(rng, base)
        return fz.mutate_bytes(rng, json.dumps(base).encode())
    fz.fuzz("server-session-ask", target, make,
            seeds=[json.dumps(ASK).encode(), json.dumps(DIRECT).encode(),
                   json.dumps(FILM).encode(), json.dumps(EPISODE).encode(), fz.deep_json(
                random.Random(1)).encode()])


def test_fuzz_a_direct_hold_s_title():
    def target(data: bytes) -> object:
        got = ss.plain(data.decode("utf-8", "replace"))
        assert len(got) <= ss.TITLE_MAX and _kept(got) and got == got.strip()
        assert "  " not in got
        return got

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, "A film\u202e\u200b\x1b[31m (2021) \u2028".encode() * 20)
    fz.fuzz("server-session-title", target, make)
    fz.linear(ss.plain, lambda n: "\u202e" * n + "a" * n, 100_000)


class _Home:
    def __init__(self, chans):
        self._chans = chans
        self._guide_path = lambda pid: "/nonexistent/epg.xml"

    def source(self, pid):
        return {"id": "p1"} if pid == "p1" else None


def test_fuzz_the_guide_s_query(monkeypatch):
    chans = [SimpleNamespace(source="p1", stream=str(i), name=f"C{i}") for i in range(150)]
    monkeypatch.setattr(sa, "device_lineup", lambda home, store, dev, chans=None: home._chans)
    api = SimpleNamespace(home=_Home(chans), store=None)
    dev = SimpleNamespace(kids=False)
    query = {"source": "p1", "from": "1767225600", "to": "1767240000",
             "streams": "1,2,3", "limit": "20"}

    def target(data: bytes) -> object:
        try:
            q = json.loads(data)
        except (ValueError, RecursionError):
            return None
        if not isinstance(q, dict):
            return None
        q = {str(k): str(v) for k, v in q.items()}
        try:
            got = sl.guide(api, dev, q, now=1767225600.0)
        except sa.ApiError as e:
            assert e.status in (400, 404, 422)
            return None
        assert len(got["items"]) <= sl.GUIDE_CHANNELS and isinstance(got["pending"], bool)
        assert 0 <= got["total"] <= len(chans)
        return got

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, query)
    fz.fuzz("server-guide-query", target, make, seeds=[json.dumps(query).encode()])


def test_fuzz_a_logo_s_bytes():
    pytest.importorskip("PyQt6.QtGui")

    def target(data: bytes) -> object:
        kind = sl.raster_kind(data)
        assert kind in ("", "png", "jpeg", "gif", "webp", "bmp")
        got = sl.to_png(data)
        if kind == "":
            assert got is None, "never decoded unless its first bytes say a raster"
        if got is not None:
            assert got.startswith(b"\x89PNG") and len(got) < 8 * sl.LOGO_SIDE ** 2
        return None

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, rng.choice((PNG, GIF, SVG)))
    fz.fuzz("server-logo-bytes", target, make, seeds=[PNG, GIF, SVG])


HOLDERS = {"holders": [{"device": "the server", "recording": "News"}, {"taken": True},
                       {"device": "TV", "channel": "One", "source": "p1", "stream": "1",
                        "sessions": ["s_" + "a" * 20]},
                       {"device": "Mac", "direct": True, "session": "s_" + "b" * 20,
                        "title": "A film"}, {"device": "Tab", "private": True}]}
OPENED = {"session": "s_" + "c" * 20, "stream_key": "A" * 22, "shared": True, "viewers": 2,
          "replaced": "s_" + "d" * 20}
STATUS = {"tuners": {"total": 2, "in_use": 1, "sources": [
    {"source": "p1", "in_use": 1, "limit": 2, "idle": 1}, {"source": "p2", "in_use": 0}]}}


def test_fuzz_what_the_server_answers_the_desktop_when_it_watches():
    from dopeiptv.core import server_link as link
    from dopeiptv.core import server_watch as sw

    def target(data: bytes) -> object:
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return None
        for h in sw.read_holders(body):
            assert len(h.device) <= 120 and _kept(h.device) and _kept(h.title)
            assert len(h.title) <= 120 and len(h.recording) <= 120 and len(h.sessions) <= 8
            assert not (h.private and (h.channel or h.title))
        assert len(sw.read_holders(body)) <= sw.HOLDERS_MAX
        try:
            o = sw.read_opened(body)
            assert o.session.startswith("s_") and len(o.session) == 22
            assert o.replaced == "" or len(o.replaced) == 22
            assert 0 < o.viewers <= 10 ** 4
        except link.LinkError as e:
            assert e.code == link.BAD_ANSWER
        try:
            c = sw.read_counts(body, at=1.0)
            for s in c.sources:
                assert 0 <= s.idle <= s.in_use and (s.limit is None or s.limit >= 1)
        except link.LinkError as e:
            assert e.code == link.BAD_ANSWER
        return None

    def make(rng: random.Random) -> bytes:
        base = rng.choice((HOLDERS, OPENED, STATUS))
        if rng.random() < 0.85:
            return fz.json_body(rng, base)
        return fz.mutate_bytes(rng, json.dumps(base).encode())
    fz.fuzz("server-watch-answers", target, make,
            seeds=[json.dumps(x).encode() for x in (HOLDERS, OPENED, STATUS)])
