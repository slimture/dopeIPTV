"""Fuzzing what the home server's API reads from outside (tests/fuzz_util.py):
the paired devices' list as stored (core/server_devices.parse_devices - a
settings file restored, edited by hand or planted), a pairing request's
body (core/server_pair.read_request - any device at home sends it), a
certificate's key as a client reads it (core/cert_pin.spki), and the API's
own requests: a query, a page's cursor and a body (services/server_api.py),
a seek of the film the window plays (services/server_host.read_seek).
Each says "not one" with the error it documents, or gives values of their
type and in range - never another exception, a hang or a RecursionError."""
from __future__ import annotations

import json
import os
import random
import re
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
            "seen": "", "profile": "k1d5a0b1"}]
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
            assert not d.kids or d.scopes in (("watch",), ("xtream",))
            # "-" alone passes too: no profile has it, so its device gets nothing.
            assert d.profile == "" or (d.kids and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", d.profile))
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
        assert len(q) <= sa.QUERY_FIELDS and all(
            len(v) <= (sa.QUERY_MAX if k in sa.WHOLE_FIELDS else sa.VALUE_MAX)
            for k, v in q.items())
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


def test_fuzz_a_seek_of_the_window_s_film():
    """`POST /api/v1/host/seek`'s body (services/server_host.read_seek): any
    paired device with control sends it. An id in the relay's own form and
    a finite place within a week, or an ApiError - never a number that is
    none, never another exception."""
    from dopeiptv.services import server_api as sa
    from dopeiptv.services import server_host as sh
    from dopeiptv.services import server_movie
    good = {"id": "m_" + "0123456789abcdef" * 1 + "01234567", "position": 1800.5}

    def target(data: bytes) -> object:
        try:
            body = sa.read_body(data)
        except sa.ApiError as e:
            assert e.status == 400
            return None
        try:
            ident, seconds = sh.read_seek(body)
        except sa.ApiError as e:
            assert e.status in (400, 422)
            return None
        assert server_movie.FILE_ID.fullmatch(ident) and type(seconds) is float
        assert 0 <= seconds <= sh.SEEK_MAX and seconds == seconds
        assert set(body) <= {"id", "position"} and not isinstance(body["position"], (bool, str))
        return ident, seconds

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.8:
            return fz.json_body(rng, good)
        return fz.mutate_bytes(rng, json.dumps(good).encode())
    seeds = [json.dumps(good).encode(), b'{"id":"m_' + b"a" * 24 + b'","position":1e999}',
             b'{"id":"m_' + b"a" * 24 + b'","position":NaN}',
             b'{"id":"m_' + b"a" * 24 + b'","position":true}',
             b'{"id":"m_' + b"a" * 24 + b'","position":' + b"9" * 400 + b"}"]
    fz.fuzz("server-host-seek", target, make, seeds=seeds)


STATUS = {"server": {"id": "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", "name": "dopeIPTV on nas",
                     "uptime": 86400},
          "tuners": {"total": 2, "in_use": 1,
                     "sources": [{"source": "a1b2c3d4", "limit": 2, "in_use": 1}]},
          "channels": [{"source": "a1b2c3d4", "stream": "1", "name": "One", "viewers": 2,
                        "since": 420, "private": False, "shared": False}, {"private": True}],
          "recordings": {"now": [{"title": "News", "state": "recording"}],
                         "next": [{"title": "Film", "state": "scheduled", "start": 1767297600}],
                         "more": 3},
          "disk": {"recordings": {"free": 120394752000, "total": 2000398934016,
                                  "floor": 1073741824}}}
DEVICE_PAGE = {"items": [{"id": "d_7f3a9c2e1b4d5a60", "name": "TV", "kind": "apple-tv",
                          "scopes": ["watch"], "kids": False, "seen": "2026-12-06"}],
               "next": None, "total": 1}
MADE = {"code": "K7PQM-2XDH9", "expires": 1767226200, "scopes": ["watch"], "kids": False}
WAITING = {"items": [{"code": "7K3F", "from": "192.168.1.20", "seconds": 90}],
           "page": ["http://127.0.0.1:3675/", "http://192.168.1.20:3675/"]}


def test_fuzz_what_dopeiptvctl_prints_of_an_answer():
    """dopeiptvctl prints what the server answered: an answer of any shape
    is "does not read" (CtlError) or lines with no control character in
    them - never another exception."""
    import io

    from dopeiptv import ctl
    cred = ctl.Credential(3676, "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", bytes(32), "", "dpl1_x")

    def target(data: bytes) -> object:
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            return None
        from dopeiptv.core.safe_json import deeper_than
        if deeper_than(doc):
            return None
        out = io.StringIO()
        for show in (lambda: ctl.show_status(doc, out), lambda: ctl.show_devices(doc, out),
                     lambda: ctl.show_pairing(doc, cred, out),
                     lambda: out.write("".join(f"{c} {w}\n" for c, w in ctl.page_requests(doc))
                                       + "".join(ctl.page_addresses(doc)))):
            try:
                show()
            except ctl.CtlError:
                pass
        text = out.getvalue()
        assert not any(ord(c) < 32 and c != "\n" for c in text), text[:200]
        return text

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice((STATUS, DEVICE_PAGE, MADE, WAITING)))
    fz.fuzz("dopeiptvctl-print", target, make,
            seeds=[json.dumps(STATUS).encode(), json.dumps(DEVICE_PAGE).encode(),
                   json.dumps(MADE).encode(), json.dumps(WAITING).encode()])


def test_fuzz_what_a_browser_asking_for_the_page_sends():
    """What a browser on the network sends the server's page while it asks
    to be allowed (services/home_server.PageKeys): its request and its
    session, each in a header of its own, and a code as dopeiptvctl hands
    it back -
    each read within its bounds, a session only for one allowed, a decision
    only for a code that waits, never an exception."""
    from dopeiptv.services import home_server as hs
    keys = hs.PageKeys()
    waiting, code = keys.ask("192.168.1.20")
    allowed, ok_code = keys.ask("192.168.1.21")
    keys.decide(ok_code, True)
    session = keys.wait(allowed)
    assert session

    def target(text: str) -> object:
        assert keys.session_ok(text) is (text == session)
        got = keys.wait(text)
        assert got is None or (text == waiting and got == "")
        decided = keys.decide(text, False) if text != code else False
        assert decided is False, "only the code that waits"
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice((waiting, session, code)))
    fz.fuzz("server-page-ask", target, make, seeds=[waiting, session, code, "", ";;=;"])


def test_fuzz_dopeiptvctl_s_credential(tmp_path):
    from dopeiptv import ctl
    from dopeiptv.core import server_identity as si
    from dopeiptv.services import server_api as sa
    folder = str(tmp_path / "tls")
    ident = si.load("3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", folder,
                    datetime(2026, 12, 6, tzinfo=timezone.utc))
    good = {"v": 1, "port": 3676, "server": ident.sid, "pin": ident.pin_text,
            "token": "dpl1_" + "A" * 43}
    path = os.path.join(folder, sa.LOCAL_FILE)

    def target(data: bytes) -> object:
        si.write_private(path, data)
        cred = ctl.read_credential(folder)
        assert 1 <= cred.port <= 65535 and len(cred.pin) == 32 and len(cred.sid) == 32
        return cred
    fz.fuzz("dopeiptvctl-credential", target, lambda rng: fz.json_body(rng, good),
            allowed=(ctl.CtlError,), seeds=[json.dumps(good).encode()])


FOUND = {"dopeiptv": "server", "v": 1, "id": "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6",
         "name": "dopeIPTV", "api": 3676}


def test_fuzz_the_search_on_the_home_network():
    """What a search reads (core/server_find.py): a question any device at
    home sends the server, an answer any device sends a client - each
    "not one" or values in range, never an exception."""
    from dopeiptv.core import server_find

    def target(data: bytes) -> object:
        assert server_find.is_question(data) in (True, False)
        got = server_find.read_answer(data, "192.168.1.20")
        if got is not None:
            assert len(got.sid) == 32 and 1 <= got.port <= 65535
            assert 0 < len(got.name) <= server_find.NAME_MAX
            assert not any(ord(c) < 32 for c in got.name)
        return got

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.5:
            return fz.json_body(rng, FOUND)
        return fz.json_body(rng, {"dopeiptv": "discover", "v": 1})
    fz.fuzz("server-find", target, make,
            seeds=[json.dumps(FOUND).encode(), server_find.QUESTION, b"", b"x" * 600])


def _mdns_seeds() -> list[bytes]:
    import struct

    from dopeiptv.providers import mdns
    ptr = mdns.query([(mdns.labels("_dopeiptv._tcp.local"), mdns.T_PTR)], 7)
    head = struct.pack("!HHHHHH", 0, 0, 3, 0, 0, 0)
    first = mdns.encode_name(mdns.labels("_dopeiptv._tcp.local")) + b"\x00\x0c\x80\x01"
    second = b"\x11dopeIPTV 3f9c0b5e\xc0\x0c\x00\xff\x00\x01"
    third = b"\x11dopeiptv-3f9c0b5e\x05local\x00\x00\x1c\x00\x01"
    return [ptr, head + first + second + third, b"", b"\x00" * 12, b"\xc0" * 600]


def test_fuzz_an_mdns_question():
    """What the server's mDNS answer reads (services/server_mdns.py): any
    packet any device at home multicasts - "not a question" or questions
    within their bounds, an answer of a bounded size, never an exception,
    a hang or a loop through a name's pointers."""
    from ipaddress import ip_interface

    from dopeiptv.core.home_net import OwnAddress
    from dopeiptv.services import server_mdns as sm

    class Sock:
        def __init__(self) -> None:
            self.sent: list[bytes] = []

        def sendto(self, data: bytes, _dest: object) -> None:
            self.sent.append(bytes(data))

        def setsockopt(self, *_a: object) -> None:
            pass

    own = [OwnAddress("eth0", ip_interface("192.168.1.20/24")),
           OwnAddress("eth0", ip_interface("fd00::20/64"))]
    clock = [0.0]

    def target(data: bytes) -> object:
        q = sm.read_query(data)
        if q is not None:
            assert 0 < len(q.questions) <= sm.QUESTIONS_MAX
            for one in q.questions:
                assert sum(len(p) + 1 for p in one.name) + 1 <= sm.NAME_MAX
                assert all(len(p) <= 63 for p in one.name)
        clock[0] += 2.0
        r = sm.Responder(lambda: ("3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", 3676),
                         addresses=lambda: list(own), clock=lambda: clock[0])
        r._read_own(force=True)
        sock = Sock()
        for addr in (("192.168.1.31", 5353), ("192.168.1.31", 40000)):
            r.one(sock, data, addr)
        for pkt in sock.sent:
            assert len(pkt) <= 1500
        return q

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, rng.choice(_mdns_seeds()),
                               tokens=[b"\xc0\x0c", b"\xc0\x00", b"\x3f", b"\x00\xff", b"\x80"])
    fz.fuzz("server-mdns", target, make, seeds=_mdns_seeds())


QR = ("dopeiptv-server:3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6:AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8:"
      "K7PQM2XDH9:192.168.1.20:3676,[fd12:3456::20]:3676")


def test_fuzz_a_pairing_qr():
    """What a device's camera reads (core/server_pair.read_qr, 7.3): any
    text a QR holds - "not one" or the parts within their bounds, an
    address only an IP address at home, never an exception."""
    import ipaddress

    from dopeiptv.core import home_net

    def target(text: str) -> object:
        got = sp.read_qr(text)
        if got is not None:
            assert len(got.sid) == 32 and len(got.pin) == 32 and sp.raw_code(got.code)
            assert 0 < len(got.addresses) <= sp.QR_ADDRESSES
            for host, port in got.addresses:
                ip = ipaddress.ip_address(host)
                assert not ip.is_loopback and home_net.is_home_client(host)
                assert 1 <= port <= 65535
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, QR, tokens=[":", ",", "[", "]", "=", "-", "_", "::1", "%eth0",
                                                "255.255.255.255", "0", "65536", "\x00"])
    fz.fuzz("server-pair-qr", target, make, seeds=[QR, "", ":" * 600, QR.upper()])


JOB = {"source": "p1", "stream": "1", "title": "News", "start": 1767297600,
       "stop": 1767301200, "programme": {"start": 1767297600, "stop": 1767301200}}


def test_fuzz_a_recording_request():
    """What a device asks of the server's recordings (services/server_rec.py):
    a Range header, a job's times and text - each read within its bounds,
    an ApiError of 422 or a value in range, never another exception."""
    from dopeiptv.services import server_api as sa
    from dopeiptv.services import server_rec as sr

    def target(data: bytes) -> object:
        text = data.decode("utf-8", "replace")
        got = sr.read_range(text, 10_000)
        assert got is None or got is False or (0 <= got[0] <= got[1] < 10_000)
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return got
        from dopeiptv.core.safe_json import deeper_than
        if not isinstance(body, dict) or deeper_than(body):
            return got
        try:
            start, stop, _p = sr._times(body, 1767290000)
            assert 0 < start < stop and stop - start <= sr.LENGTH_MAX
        except sa.ApiError as e:
            assert e.status == 422
        t = sr._text(body.get("title"))
        assert len(t) <= sr.TITLE_MAX and not any(ord(c) < 32 for c in t)
        return got

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.3:
            return fz.mutate_text(rng, "bytes=100-199").encode("utf-8", "surrogatepass")
        return fz.json_body(rng, JOB)
    fz.fuzz("server-recording-request", target, make,
            seeds=[json.dumps(JOB).encode(), b"bytes=0-", b"bytes=-5"])


LINK_ANSWERS = [STATUS, DEVICE_PAGE,
                {"items": [{"id": "a1b2c3d4e5", "title": "News at Nine", "channel": "One",
                            "source": "a1b2c3d4", "stream": "12345", "start": 1767297420,
                            "stop": 1767301500, "state": "held", "by": "server", "rule": None,
                            "private": False, "error": ""},
                           {"id": "b1b2c3d4e5", "title": "", "channel": "", "start": 1767290000,
                            "stop": None, "state": "failed", "private": True,
                            "error": "NO_ROOM"}]},
                {"window": True, "media": {"id": "m_" + "a" * 24, "name": "Film",
                 "kind": "film", "position": 57.8, "format": "mkv", "indexed": True}},
                {"window": True, "media": {"id": "l_" + "1" * 20, "name": "Show",
                 "kind": "episode", "episode": "Pilot", "position": 1, "format": "mp4"}},
                {"poster": "https://image.tmdb.org/t/p/w500/art.jpg"},
                {"known": ["p1", "p2"], "matches": ["p1"]},
                {"known": ["p1"], "matches": ["p2"]},
                {"items": [{"id": "r_" + "a" * 20, "title": "News", "channel": "One",
                            "start": 1767297420, "length": None, "size": 1288490188,
                            "format": "mp4", "folder": ""}], "next": None},
                {"items": [{"id": "a1b2c3d4", "name": "Example", "kind": "xtream",
                            "limit": 2, "in_use": 1}]},
                {"id": "a1b2c3d4e5", "title": "News", "channel": "One", "start": 1,
                 "stop": 2, "state": "scheduled", "private": False},
                {"server": {"id": "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", "name": "dopeIPTV"}},
                {"id": "l_" + "2" * 20, "kind": "film", "name": "Heat", "year": "1995",
                 "plot": "A crew of thieves.\u202e\n", "resume": None}]


def test_fuzz_what_the_app_reads_of_the_server(monkeypatch):
    """What the desktop reads of the home server (core/server_link.py): its
    status, devices, recordings, sources, a job, media, its info and a
    library file's words a download keeps (``read_lib_about``) - each a
    LinkError or values of their type, in range and with no control
    character, never another exception."""
    from dopeiptv.core import server_link as sl
    from dopeiptv.services import server_art
    paired = sl.Paired("0" * 32, "Home", "127.0.0.1", 3676, bytes(32), "d_" + "1" * 16,
                       ("watch",), False)
    reply = None
    monkeypatch.setattr(sl, "request", lambda *a, **k: reply)

    def plain(t: str) -> None:
        assert isinstance(t, str) and not any(ord(c) < 32 or ord(c) == 0x7F for c in t), t[:80]

    def target(data: bytes) -> object:
        nonlocal reply
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            return None
        from dopeiptv.core.safe_json import deeper_than
        if deeper_than(doc):
            return None
        out = []
        reply = doc
        item = sl._host_item(doc)
        if item and item.media:
            plain(item.name)
            plain(item.programme)
            assert item.media in ("film", "episode") and 0 <= item.position <= 604800
            if item.joinable:
                assert sl._MOVIE.fullmatch(item.stream) or sl._LID.fullmatch(item.stream)
        about = sl.read_lib_about(doc)
        plain(about["plot"])
        assert set(about) == {"year", "plot"} and len(about["plot"]) <= sl.LIB_PLOT_MAX
        assert not about["year"] or (len(about["year"]) == 4 and about["year"].isascii()
                                     and about["year"].isdigit())
        url = server_art._poster(doc.get("poster") if isinstance(doc, dict) else doc)
        if url:
            plain(url)
            assert url.startswith("https://image.tmdb.org/t/p/w500/")
            assert url.count("/") == 6 and not any(c in url for c in "?#%")
        try:
            known, matches = sl.match_live_account(paired, "0" * 64)
        except sl.LinkError:
            pass
        else:
            assert matches <= known and len(known) <= 200
            assert all(sl._ID.fullmatch(value) for value in known)
        for read in (sl.read_status, sl.read_devices, sl.read_recordings, sl.read_sources,
                     sl.read_job, sl.read_jobs, sl.read_info):
            try:
                out.append(read(doc))
            except sl.LinkError:
                continue
        for got in out:
            if isinstance(got, sl.Status):
                assert 0 <= got.total <= 10 ** 4 and 0 <= got.more <= 10 ** 6
                for title, channel, state, start, _p in got.now + got.next:
                    plain(title)
                    plain(channel)
                    assert state in sl.JOB_STATES and 0 <= start <= 10 ** 11
            elif isinstance(got, tuple) and got and isinstance(got[0], list):
                for item in got[0]:
                    if isinstance(item, sl.Recording):
                        plain(item.title)
                        assert item.format in sl.FORMATS and item.size >= 0
                    elif isinstance(item, sl.Device):
                        plain(item.name)
            elif isinstance(got, list) and any(isinstance(j, sl.Job) for j in got):
                assert len(got) <= 500
                for job in got:
                    assert isinstance(job, sl.Job)
                    plain(job.title)
                    plain(job.error)
                    assert job.state in sl.JOB_STATES and len(job.error) <= 64
            if isinstance(got, sl.Job):
                plain(got.title)
                plain(got.error)
                assert got.state in sl.JOB_STATES
                assert not got.private or (got.title, got.channel, got.error) == ("", "", "")
        return out

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice(LINK_ANSWERS))
    fz.fuzz("server-link-answers", target, make,
            seeds=[json.dumps(a).encode() for a in LINK_ANSWERS])


def test_fuzz_the_virtual_channel_guide():
    """A paired server's schedule yields bounded, consecutive slots or BAD_ANSWER."""
    import re

    from dopeiptv.core import server_link as sl, virtual_channels as vc
    sid, now = "b" * 32, 1767290000
    row = {"id": "a" * 32, "name": "Sunday", "guide": [
        {"title": "First", "start": 10.125, "end": 40.125, "fmt": "mp4"},
        {"title": "Next", "start": 40.125, "end": 80, "fmt": "mkv"}]}
    good = {"now": 35, "items": [row]}

    def target(doc):
        try:
            channels = sl.read_virtual(doc, sid, now)
        except sl.LinkError as e:
            assert e.code == sl.BAD_ANSWER
            return None
        assert len({c.uid for c in channels}) == len(channels) <= vc.MAX_CHANNELS
        for channel, item in zip(channels, doc["items"], strict=True):
            assert re.fullmatch(r"[0-9a-f]{32}", item["id"])
            assert channel.uid == f"server:{sid}:{item['id']}"
            assert channel.name.isprintable() and 0 < len(channel.name) <= 60
            assert 1 <= len(channel.slots) <= 12
            first = item["guide"][0]
            assert first["start"] <= doc["now"] < first["end"]
            assert channel.slots[0].start <= now <= channel.slots[0].end
            previous = None
            for slot, raw in zip(channel.slots, item["guide"], strict=True):
                assert slot.ident == f"v_{item['id']}_{round(raw['start'] * 1000)}"
                assert "." + slot.fmt in vc.EXTENSIONS
                assert slot.title.isprintable() and 0 < len(slot.title) <= sl.TEXT_MAX
                assert previous is None or previous == slot.start
                assert 1 <= raw["end"] - raw["start"] <= 7 * 86400
                previous = slot.end
        return channels

    fz.fuzz("server-link-virtual", target, lambda rng: fz.json_value(rng, good),
            seeds=[good, dict(good, items=[row, row]), dict(good, now=float("nan"))])


def test_fuzz_the_pairing_as_kept_and_an_address_as_typed():
    """The pairing the settings hold (a settings file restored, edited by
    hand or planted) and an address as typed: None or a pairing whose every
    field is in range; an address at home or LinkError(ADDRESS)."""
    from dopeiptv.core import server_link as sl
    good = {"v": 1, "id": "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", "name": "dopeIPTV",
            "host": "192.168.1.20", "port": 3676, "pin": "sha256/" + "A" * 43 + "=",
            "device": "d_7f3a9c2e1b4d5a60", "scopes": ["record"], "kids": False}

    class S:
        def __init__(self, raw: str) -> None:
            self.raw = raw

        def value(self, key: str, default: object = None) -> object:
            return self.raw if key == sl.K_PAIRED else "dpt1_" + "A" * 43

    def target(data: bytes) -> object:
        text = data.decode("utf-8", "replace")
        got = sl.load(S(text))
        if got is not None:
            assert len(got.pin) == 32 and 1 <= got.port <= 65535 and got.scopes
            assert not got.kids or got.scopes == ("watch",)
        try:
            host, port = sl.parse_address(text)
            assert host and 1 <= port <= 65535 and "/" not in host and "@" not in host
        except sl.LinkError as e:
            assert e.code == sl.ADDRESS
        return got

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.3:
            return fz.mutate_text(rng, "https://nas.local:3676/").encode("utf-8", "surrogatepass")
        return fz.json_body(rng, good)
    fz.fuzz("server-link-kept", target, make, seeds=[json.dumps(good).encode(), b"10.0.0.1"])


def test_fuzz_a_client_hello_s_name():
    """A ClientHello's first bytes from any address on the internet while
    devices away are let in (core/tls_hello.py): a name of printable ASCII
    in lower case within NAME_MAX, None, or Incomplete - never another
    exception, and never more read than MAX_BYTES."""
    from dopeiptv.core import tls_hello
    from tests.test_server_remote import _hello
    seeds = [_hello("0123456789abcdef.dopeiptv.invalid"), _hello(None)]

    def target(data: bytes) -> object:
        try:
            got = tls_hello.server_name(data)
        except tls_hello.Incomplete:
            assert len(data) < tls_hello.MAX_BYTES
            return None
        assert got is None or (0 < len(got) <= tls_hello.NAME_MAX and got == got.lower()
                               and all(0x21 <= ord(c) <= 0x7E for c in got))
        return got

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, rng.choice(seeds))
    fz.fuzz("client-hello", target, make, seeds=seeds)


def test_fuzz_what_the_server_says_this_computer_may_do():
    """``/info``'s ``device`` as the desktop reads its own rights from it
    (core/server_link.read_rights): scopes there are, at least one, a
    child's device watching and no more - else the pairing's own -, never
    an exception."""
    from dopeiptv.core import server_devices as sd
    from dopeiptv.core import server_link as sl
    paired = sl.Paired("0" * 32, "Home", "127.0.0.1", 3676, bytes(32), "d_" + "1" * 16,
                       ("watch", "control"), False)
    kid = sl.Paired("0" * 32, "Home", "127.0.0.1", 3676, bytes(32), "d_" + "1" * 16,
                    ("watch",), True)
    good = {"id": paired.device, "name": "MacBook", "kind": "desktop",
            "scopes": ["watch", "control"], "kids": False}

    def target(data: bytes) -> object:
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            return None
        from dopeiptv.core.safe_json import deeper_than
        if deeper_than(doc):
            return None
        for mine in (paired, kid):
            scopes, kids = sl.read_rights(doc, mine)
            assert isinstance(kids, bool) and scopes and len(set(scopes)) == len(scopes)
            assert all(s in sd.SCOPES for s in scopes)
            assert not kids or scopes == ("watch",)
            if not (isinstance(doc, dict) and doc.get("id") == mine.device):
                assert (scopes, kids) == (mine.scopes, mine.kids), "another device's is not its"
        return None

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, good)
    fz.fuzz("server-link-rights", target, make,
            seeds=[json.dumps(good).encode(), json.dumps(dict(good, kids=True)).encode(), b"{}"])


def test_fuzz_what_the_server_says_of_reaching_it_from_away():
    """``/info``'s ``remote`` as the desktop reads it, and as kept with the
    pairing (core/server_link.read_away, load): None or a hidden name of its
    form and literal addresses - a home one at home, one on the internet on
    the internet and of its family - at most AWAY_MAX, never another
    exception."""
    import ipaddress

    from dopeiptv.core import home_gate, remote_find
    from dopeiptv.core import server_link as sl
    good = {"on": True, "name": "0123456789abcdef.dopeiptv.invalid",
            "addresses": [{"kind": "home", "host": "192.168.1.20", "port": 3676},
                          {"kind": "ipv6", "host": "2001:4860:4860::8888", "port": 3676},
                          {"kind": "ipv4", "host": "81.2.69.160", "port": 40000}]}
    kept = {"v": 1, "id": "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", "name": "dopeIPTV",
            "host": "192.168.1.20", "port": 3676, "pin": "sha256/" + "A" * 43 + "=",
            "device": "d_7f3a9c2e1b4d5a60", "scopes": ["watch"], "kids": False}

    class S:
        def __init__(self, raw: str) -> None:
            self.raw = raw

        def value(self, key: str, default: object = None) -> object:
            return self.raw if key == sl.K_PAIRED else "dpt1_" + "A" * 43

    def check(away: object) -> None:
        if away is None:
            return
        assert isinstance(away, sl.Away) and len(away.addresses) <= sl.AWAY_MAX
        assert away.name.endswith(remote_find.NAME_SUFFIX) and len(away.name) == 33
        for kind, host, port in away.addresses:
            ip = ipaddress.ip_address(host)
            assert 1 <= port <= 65535 and kind in sl.AWAY_KINDS
            if kind == sl.HOME:
                assert home_gate.at_home(host)
            else:
                assert remote_find.outside_address(host)
                assert ip.version == (6 if kind == sl.IPV6 else 4)

    def target(data: bytes) -> object:
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            return None
        from dopeiptv.core.safe_json import deeper_than
        if deeper_than(doc):
            return None
        got = sl.read_away(doc)
        check(got)
        paired = sl.load(S(json.dumps({**kept, "away": doc})))
        if paired is not None:
            check(paired.away)
        return got

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, good)
    fz.fuzz("server-link-away", target, make, seeds=[json.dumps(good).encode(), b"{}"])
