"""Films and series as .strm files for Jellyfin, Emby and Kodi
(core/strm_export.py) and what they point at - server mode's own addresses
(services/vod_serve.py): the layout the media servers read, only what the
source's lists show, nothing outside the folder (no link followed), a
second export that brings the folder up to date and removes only what it
wrote, and the server handing a title out under its token, its range, as
one more connection counted with the restream's - the app's own first."""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.core import strm_export as se
from dopeiptv.services import vod_serve as vs
from tests import fuzz_util as fz

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE, TOKEN = "http://192.168.1.5:3675", "tok-" + "x" * 20
#: The .strm files' own key, and the export it is of (core/strm_served.py).
KEY, EXPORT = "k" * 32, "0123456789abcdef"


class _Client:
    def __init__(self) -> None:
        self.films = [{"stream_id": 1, "name": "Inception (2010)", "category_id": "1",
                       "container_extension": "mkv"},
                      {"stream_id": 2, "name": "Hidden film", "category_id": "9"},
                      {"stream_id": 3, "name": "Night / Day: 2", "category_id": "1", "year": "2014"},
                      {"stream_id": 4, "name": "Inception", "category_id": "1", "year": "2010"},
                      {"stream_id": 5, "name": "Grown-up", "category_id": "3"}]
        self.series = [{"series_id": 10, "name": "The Show", "category_id": "1"},
                       {"series_id": 11, "name": "Broken", "category_id": "1"}]
        self.infos = {"10": {"episodes": {"1": [{"id": "100", "episode_num": 1, "container_extension": "mp4"},
                                                {"id": "101", "episode_num": "2"}],
                                          "2": [{"id": "200", "episode_num": 1, "season": 2},
                                                {"id": "bad id", "episode_num": 3},
                                                {"id": "201"}]}}}
        self.fail = {"11"}

    def vod_streams(self, _cat=None):
        return list(self.films)

    def vod_categories(self):
        return [{"category_id": "1", "category_name": "Films"}, {"category_id": "3", "category_name": "XXX"}]

    def series_list(self, _cat=None):
        return list(self.series)

    def series_categories(self):
        return [{"category_id": "1", "category_name": "Shows"}]

    def series_info(self, sid):
        if str(sid) in self.fail:
            raise ConnectionError("down")
        return self.infos.get(str(sid), {})

    def vod_url(self, sid, ext=None):
        return f"http://provider.invalid/movie/user/pass/{sid}.{ext}"

    def episode_url(self, eid, ext=None):
        return f"http://provider.invalid/series/user/pass/{eid}.{ext}"


def _keep(mode, row):
    return str(row.get("category_id")) not in ("9", "3")


def _addr(kind, ident, ext, sid):
    return vs.address(BASE, KEY, "p1", kind, ident, ext, sid)


def _export(root, client=None, pid="p1", **kw):
    kw.setdefault("cats", ["1"])
    return se.Export(str(root), pid, client or _Client(), _addr, _keep, pause=0, **kw).run()


def _files(root):
    out = {}
    for d, _dirs, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = open(p, encoding="utf-8").read()
    return out


def test_the_layout_the_media_servers_read_and_only_what_the_lists_show(tmp_path):
    got = _export(tmp_path)
    files = _files(tmp_path)
    assert files.pop(se.MANIFEST)
    assert files == {
        "Movies/Inception (2010)/Inception (2010).strm":
            f"{BASE}/vod/p1/m/1.mkv?token={KEY}\n",
        "Movies/Inception (2010) (2)/Inception (2010) (2).strm":
            f"{BASE}/vod/p1/m/4.mp4?token={KEY}\n",
        "Movies/Night  Day 2 (2014)/Night  Day 2 (2014).strm":
            f"{BASE}/vod/p1/m/3.mp4?token={KEY}\n",
        "Shows/The Show/Season 01/The Show S01E01.strm": f"{BASE}/vod/p1/e/10/100.mp4?token={KEY}\n",
        "Shows/The Show/Season 01/The Show S01E02.strm": f"{BASE}/vod/p1/e/10/101.mp4?token={KEY}\n",
        "Shows/The Show/Season 02/The Show S02E01.strm": f"{BASE}/vod/p1/e/10/200.mp4?token={KEY}\n",
    }, files
    assert (got.films, got.episodes, got.failed_series, got.removed) == (3, 3, 1, 0)
    # Nothing of the provider's address, nor its login, in any file.
    assert not any("provider.invalid" in t or "pass" in t for t in files.values())


def test_a_second_export_brings_the_folder_up_to_date_and_touches_nothing_else(tmp_path):
    _export(tmp_path)
    mine = tmp_path / "Movies" / "My own" / "My own.strm"
    mine.parent.mkdir(parents=True)
    mine.write_text("http://elsewhere/film.mkv\n")
    own_note = tmp_path / "Movies" / "Inception (2010)" / "notes.txt"
    own_note.write_text("mine")
    c = _Client()
    c.films = [f for f in c.films if f["stream_id"] != 3]          # gone from the source
    c.infos["10"]["episodes"]["2"] = []                              # a season gone
    got = _export(tmp_path, c)
    files = _files(tmp_path)
    assert "Movies/Night  Day 2 (2014)/Night  Day 2 (2014).strm" not in files
    assert not (tmp_path / "Movies" / "Night  Day 2 (2014)").exists()       # its folder, empty, gone
    assert not (tmp_path / "Shows" / "The Show" / "Season 02").exists()
    assert files["Movies/My own/My own.strm"] == "http://elsewhere/film.mkv\n"
    assert files["Movies/Inception (2010)/notes.txt"] == "mine"
    assert got.removed == 2 and got.unchanged == 4
    # A file of the person's own where the export would write: left alone.
    target = tmp_path / "Shows" / "The Show" / "Season 01" / "The Show S01E01.strm"
    manifest = json.loads((tmp_path / se.MANIFEST).read_text())
    manifest["sources"]["p1"]["series"]["10"].pop("Shows/The Show/Season 01/The Show S01E01.strm")
    (tmp_path / se.MANIFEST).write_text(json.dumps(manifest))
    target.write_text("my own words\n")
    got = _export(tmp_path, c)
    assert target.read_text() == "my own words\n" and got.skipped == 1


def test_a_series_not_read_keeps_its_files_and_another_sources_stay(tmp_path):
    c = _Client()
    c.fail = set()
    c.infos["11"] = {"episodes": {"1": [{"id": "300", "episode_num": 1}]}}
    _export(tmp_path, c)
    other = _Client()
    other.series = []
    _export(tmp_path, other, pid="p2", cats=[])          # the same films from another source
    files = _files(tmp_path)
    # Never under the first one's names: a name of their own.
    assert files["Movies/Inception (2010)/Inception (2010).strm"].endswith("/vod/p1/m/1.mkv?token=" + KEY + "\n")
    p1 = {"/".join(p) for p in se.read_state(str(tmp_path))["p1"].files()}
    p2 = {k for k in files if k.startswith("Movies/") and k not in p1}
    assert len(p2) == 3, p2
    c.fail = {"11"}
    got = _export(tmp_path, c)
    files = _files(tmp_path)
    assert "Shows/Broken/Season 01/Broken S01E01.strm" in files and got.failed_series == 1
    c.films = [f for f in c.films if f["stream_id"] == 3]
    _export(tmp_path, c)
    files = _files(tmp_path)
    assert "Movies/Inception (2010)/Inception (2010).strm" not in files
    # Source p2's films stay.
    assert p2 <= set(files)
    # A list that comes back empty changes nothing.
    c.films, c.series = [], []
    got = _export(tmp_path, c)
    assert _files(tmp_path) == files and got.removed == 0


@pytest.mark.skipif(os.name != "posix", reason="links as POSIX makes them")
def test_nothing_is_written_through_a_link_or_outside_the_folder(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "Movies").symlink_to(outside, target_is_directory=True)
    (root / "Shows").mkdir()
    (root / "Shows" / "The Show").mkdir()
    (outside / "keep.strm").write_text("x")
    (root / "Shows" / "The Show" / "Season 01").symlink_to(outside, target_is_directory=True)
    # A manifest that names a path outside, and one through the link.
    (root / se.MANIFEST).write_text(json.dumps({"sources": {"p1": {
        "files": ["../outside/keep.strm", "Movies/keep.strm", "/etc/passwd"], "dirs": [".."]}}}))
    got = _export(root)
    assert sorted(os.listdir(outside)) == ["keep.strm"]
    assert (outside / "keep.strm").read_text() == "x"
    assert got.skipped == 5                      # three films, two episodes behind the links
    assert (root / "Shows" / "The Show" / "Season 02" / "The Show S02E01.strm").exists()
    assert se.read_state(str(root))["p1"].files() == {
        ("Shows", "The Show", "Season 02", "The Show S02E01.strm")}


def test_cancelled_writes_nothing(tmp_path):
    stop = se.Export(str(tmp_path), "p1", _Client(), _addr, _keep, pause=0)
    stop.cancel()
    with pytest.raises(se.Cancelled):
        stop.run()
    assert os.listdir(tmp_path) == []


def test_fuzz_the_folders_manifest(tmp_path):
    seeds = [json.dumps({"app": "dopeIPTV", "version": 1, "sources": {"p1": {
        "files": ["Movies/A (2000)/A (2000).strm", "Shows/S/Season 01/S S01E01.strm"],
        "dirs": ["Movies/A (2000)"]}}}),
        json.dumps({"app": "dopeIPTV", "version": 2, "export": {"id": EXPORT, "key": KEY},
                    "sources": {"p1": {
                        "films": {"Movies/A (2000)/A (2000).strm": ["1", "mkv"]},
                        "series": {"10": {"Shows/S/Season 01/S S01E01.strm": ["100", "mp4"]}},
                        "dirs": ["Movies/A (2000)", "Shows/S"], "stamp": "http://x/vod",
                        "round": {"cats": ["1", "2"], "done": ["10"], "complete": False}}}})]

    def target(text: str) -> object:
        (tmp_path / se.MANIFEST).write_text(text, encoding="utf-8", errors="surrogatepass")
        got = se.read_state(str(tmp_path))
        for k in got.values():
            for parts in k.files() | k.dirs:
                assert parts[0] in (se.MOVIES, se.SHOWS)
                assert all(p not in ("", ".", "..") and "/" not in p and "\\" not in p for p in parts)
            for t in k.titles():
                assert t[0] in ("m", "e") and all(se._ID.fullmatch(x) for x in t[1:])
            if k.round is not None:
                assert k.round.cats and all(se._ID.fullmatch(c) for c in k.round.cats)
                assert isinstance(k.round.complete, bool)
        se.read_export(str(tmp_path))
        return got
    fz.fuzz("strm-manifest", target, lambda rng: fz.mutate_text(rng, rng.choice(seeds), tokens=(
        "..", "/", "\\", '"', "[", "]", "{", "}", "\x00", ".strm", "true", "null", "1e999")),
        seeds=seeds, allowed=(UnicodeEncodeError,))


# -- the server's side ---------------------------------------------------------------------

def test_a_vod_address_reads_back_and_nothing_else_does():
    assert vs.parse("/vod/p1/m/42.mkv") == ("p1", "m", "", "42", "mkv")
    assert vs.parse("/vod/p%201/e/7/8.MP4") == ("p 1", "e", "7", "8", "mp4")
    for bad in ("/vod/p1/m/42", "/vod/p1/x/42.mkv", "/vod/p1/m/../42.mkv", "/vod//m/1.mp4",
                "/vod/p1/e/1.mp4", "/vod/p1/m/a b.mp4", "/vod/p1/m/1.toolong", "/stream/p1/1",
                "/vod/p1/e/x/y/z.mp4", "/vod/p%2F1/m/1.mp4"):
        assert vs.parse(bad) is None, bad
    assert vs.address(BASE, KEY, "p 1", "e", "8", "mp4", "7") == \
        f"{BASE}/vod/p%201/e/7/8.mp4?token={KEY}"
    assert vs.content_type("video/x-matroska; charset=x", "mkv") == "video/x-matroska"
    assert vs.content_type("", "mkv") == "video/x-matroska"
    assert vs.content_type("text/html", "mp4") is None
    assert vs.asked_range("bytes=100-") == "bytes=100-" and vs.asked_range("bytes=5-2") is None
    assert vs.asked_range("bytes=0-1,5-6") is None and vs.asked_range("items=0-1") is None


def test_fuzz_vod_addresses():
    seeds = ("/vod/p1/m/42.mkv", "/vod/p1/e/7/8.mp4")

    def target(path: str) -> object:
        got = vs.parse(path)
        assert got is None or (got[1] in ("m", "e") and "/" not in got[3])
        return got
    fz.fuzz("vod-path", target, lambda rng: fz.mutate_text(rng, rng.choice(seeds), tokens=(
        "/", "%2F", "..", ".", "m", "e", "%00")), seeds=list(seeds))


def test_the_catalogue_hands_out_what_the_lists_show():
    c = _Client()
    filters = {"vod": ({"9"}, {"4"}), "series": (set(), set())}
    adult = [False]
    cat = vs.Catalogue(lambda pid: c, lambda pid, mode: filters.get(mode), lambda: adult[0])
    assert cat.film("p1", "1")["name"] == "Inception (2010)"
    assert cat.film("p1", "2") is None              # a hidden category
    assert cat.film("p1", "4") is None              # hidden by hand
    assert cat.film("p1", "5") is None              # for adults
    adult[0] = True
    assert cat.film("p1", "5") is not None
    assert cat.series("p1", "10")["series_id"] == 10 and cat.series("p1", "99") is None
    none = vs.Catalogue(lambda pid: c, lambda pid, mode: None, lambda: True)
    assert none.film("p1", "1") is None             # what its lists show not known: nothing


class _Files(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.body = bytes(range(256)) * 2000
        self.opened = 0
        self.gzip = False
        self.asked: list[dict] = []
        self.lock = threading.Lock()
        self.hold = threading.Event()
        super().__init__(("127.0.0.1", 0), _FileHandler)


class _FileHandler(BaseHTTPRequestHandler):
    server: _Files

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        srv = self.server
        with srv.lock:
            srv.opened += 1
        if self.path.endswith("/page.mp4"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>expired</html>")
            return
        srv.asked.append(dict(self.headers))
        if srv.gzip:
            import gzip
            packed = gzip.compress(srv.body)
            self.send_response(206 if self.headers.get("Range") else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(packed)))
            self.end_headers()
            self.wfile.write(packed)
            return
        body, code = srv.body, 200
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            body, code = body[start:], 206
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(body)))
        if code == 206:
            self.send_header("Content-Range", f"bytes {len(srv.body) - len(body)}-{len(srv.body) - 1}/{len(srv.body)}")
        self.end_headers()
        try:
            if "/slow/" in self.path:
                # More than one chunk the server hands on, then it holds on.
                self.wfile.write(body[:vs.CHUNK + 1000])
                self.wfile.flush()
                srv.hold.wait(10)
                self.wfile.write(body[vs.CHUNK + 1000:])
                return
            self.wfile.write(body)
        except OSError:
            pass


@pytest.fixture
def vod_server(tmp_path):
    from dopeiptv.core import hdhr
    from dopeiptv.core.dvr_pool import DvrPool
    from dopeiptv.services import home_server as hs
    files = _Files()
    threading.Thread(target=files.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{files.server_address[1]}"

    class Client(_Client):
        def vod_url(self, sid, ext=None):
            return f"{base}/{'slow/' if str(sid) == '3' else ''}{'page' if str(sid) == '4' else sid}.{ext}"

        def episode_url(self, eid, ext=None):
            return f"{base}/{eid}.{ext}"

        def series_info(self, sid):
            self.asked = getattr(self, "asked", 0) + 1
            return super().series_info(sid)

    client = Client()
    client.films[3]["category_id"] = "1"

    class Host:
        def __init__(self, pool):
            self._pool, self.app = pool, 0

        def sources(self):
            return [{"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid"}]

        def filters(self, pid):
            return set(), set(), {}

        def catalogue_filters(self, pid, mode):
            return ({"9"}, set())

        def strm_keys(self):
            from dopeiptv.core import strm_served
            return {EXPORT: strm_served.key_hash(KEY)}

        def strm_titles_path(self):
            return self.titles

        def app_use(self, pid):
            return self.app, []

        def app_session(self, pid, sid):
            return None

        def pool(self):
            return self._pool

    from dopeiptv.core import strm_served
    pool = DvrPool(tmp_path, 60.0, 10**9, min_free=0)
    host = Host(pool)
    # What an export wrote: these titles alone open.
    host.titles = str(tmp_path / strm_served.TITLES)
    strm_served.record(host.titles, EXPORT, "/media/library", "p1", {
        ("m", "1"), ("m", "2"), ("m", "3"), ("m", "4"), ("e", "10", "100"), ("e", "10", "200")})
    host.client = client
    cfg = hs.Config(open=hs.OPEN_OFF, port=0, tuners=0, token=TOKEN, device_id=hdhr.new_device_id())
    srv = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0, make_client=lambda _pl: client,
                        guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    srv.start()
    yield srv, host, files
    files.hold.set()
    srv.stop()
    pool.close_all(wait=2.0)
    files.shutdown()
    files.server_close()


def _open(srv, path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}{path}", headers=headers or {})
    return OPENER.open(req, timeout=10)


def test_the_server_hands_a_title_out_under_its_token_and_its_range(vod_server):
    srv, _host, files = vod_server
    r = _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert r.status == 200 and r.headers["Content-Type"] == "video/mp4"
    assert r.read() == files.body
    r = _open(srv, f"/vod/p1/m/1.mkv?token={KEY}", {"Range": "bytes=1000-"})
    assert r.status == 206 and r.headers["Content-Range"] == f"bytes 1000-{len(files.body) - 1}/{len(files.body)}"
    assert r.read() == files.body[1000:]
    r = _open(srv, f"/vod/p1/e/10/200.mp4?token={KEY}")
    assert r.status == 200 and r.read() == files.body
    assert getattr(_host.client, "asked", 0) == 0       # nothing asked of the provider for it
    for path, code in (("/vod/p1/m/1.mkv", 401), (f"/vod/p1/m/2.mp4?token={KEY}", 404),
                       (f"/vod/p9/m/1.mp4?token={KEY}", 404), (f"/vod/p1/m/4.mp4?token={KEY}", 502),
                       (f"/vod/p1/e/10/999.mp4?token={KEY}", 404)):
        with pytest.raises(urllib.error.HTTPError) as e:
            _open(srv, path)
        assert e.value.code == code, path
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}", {"Sec-Fetch-Site": "cross-site"})
    assert e.value.code == 403
    # Every read let go - by the server's thread, just after its answer.
    end = time.monotonic() + 5
    while srv.restream.in_use("p1") and time.monotonic() < end:
        time.sleep(0.01)
    assert srv.restream.in_use("p1") == 0


def test_the_files_key_opens_the_titles_alone_and_the_playlist_token_none_of_them(vod_server,
                                                                                    monkeypatch):
    from dopeiptv.services import home_server as hs
    srv, _host, _files = vod_server
    counted = []
    real = hs.home_gate.wrong_token
    monkeypatch.setattr(hs.home_gate, "wrong_token",
                        lambda *a, **k: (counted.append(a[1]), real(*a, **k))[1])
    # The playlist's token opens no title.
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={TOKEN}")
    assert e.value.code == 401 and counted == ["127.0.0.1"]
    # The files' key opens nothing but the titles: no stream, playlist, guide or
    # the page's API (the page itself holds no secret and asks for a session).
    for path in (f"/stream/p1/1?token={KEY}", f"/playlist.m3u?token={KEY}", f"/xmltv.xml?token={KEY}",
                 f"/api/status?token={KEY}", f"/api/settings?token={KEY}", f"/t/{KEY}/discover.json"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _open(srv, path)
        assert e.value.code in (401, 404), path
    assert _open(srv, "/vod/p1/m/1.mkv", {"X-Dopeiptv-Token": KEY}).status == 200
    # Forgotten: nothing opens.
    _host.strm_keys = lambda: {}
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert e.value.code == 401


def test_keys_that_could_not_be_read_count_no_wrong_token(vod_server, monkeypatch):
    """The window answers the server's question on its own thread: busy,
    it says nothing in time - a media server's right key is then neither
    refused as wrong nor counted towards its lock-out."""
    from dopeiptv.services import home_server as hs
    srv, host, _f = vod_server
    counted = []
    monkeypatch.setattr(hs.home_gate, "wrong_token", lambda *a, **k: counted.append(a[1]))

    def busy():
        raise TimeoutError("the app is busy")
    host.strm_keys = busy
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert e.value.code == 503 and counted == []


def test_a_title_comes_with_the_servers_own_headers_and_no_size_that_is_not_its(vod_server):
    """The video answer as every answer of server mode's (nosniff, no
    referrer, no frame); the provider asked for the bytes as they are, and
    one that packs them all the same handed on unpacked without the packed
    size - a range of packed bytes refused."""
    from dopeiptv.services import home_server as hs
    srv, _host, files = vod_server
    for method in ("GET", "HEAD"):
        req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/vod/p1/m/1.mkv?token={KEY}",
                                     method=method)
        r = OPENER.open(req, timeout=10)
        for k, v in hs.SAFE_HEADERS.items():
            assert r.headers[k] == v, (method, k)
        assert r.headers[hs.MARK] and r.headers["Cache-Control"] == "no-store"
        r.read()
    assert files.asked[-1]["Accept-Encoding"] == "identity"
    files.gzip = True
    r = _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert r.headers["Content-Length"] is None and r.headers["Content-Encoding"] is None
    assert r.read() == files.body
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}", {"Range": "bytes=10-"})
    assert e.value.code == 502


def test_a_portals_title_is_none_before_anything_is_asked_of_it(vod_server):
    """A Stalker / Ministra portal lists a page at a time: /vod/ never
    pages its catalogue - its id, even one on record, is 404 before any
    request (services/vod_serve.paged)."""
    srv, host, files = vod_server
    calls = []
    client = host.client
    for name in ("vod_streams", "series_list", "vod_categories", "series_categories", "vod_url"):
        real = getattr(client, name)
        setattr(client, name, lambda *a, _n=name, _r=real, **k: (calls.append(_n), _r(*a, **k))[1])
    assert _open(srv, f"/vod/p1/m/1.mkv?token={KEY}", ).status == 200 and calls
    del calls[:]
    opened = files.opened
    srv.vod._lists.clear()
    host.sources = lambda: [{"id": "p1", "name": "Portal", "kind": "stalker",
                             "server": "http://x.invalid"}]
    for path in (f"/vod/p1/m/1.mkv?token={KEY}", f"/vod/p1/e/10/100.mp4?token={KEY}"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _open(srv, path)
        assert e.value.code == 404, path
    assert calls == [] and files.opened == opened

    class Portal(_Client):
        paged_lists = True
    portal = Portal()
    portal.vod_streams = portal.series_list = lambda *_a: calls.append("paged") or []
    cat = vs.Catalogue(lambda _pid: portal, lambda _pid, _mode: (set(), set()), lambda: False)
    assert cat.film("p1", "1") is None and cat.series("p1", "10") is None and calls == []


def test_the_server_opens_only_what_an_export_wrote(vod_server, tmp_path):
    from dopeiptv.core import strm_served
    srv, host, files = vod_server
    client = host.client
    looked = []
    real_film = srv.vod.film
    srv.vod.film = lambda pid, fid: (looked.append(fid), real_film(pid, fid))[1]
    # A title the lists show that no export wrote: 404, before anything is
    # asked of the provider or its lists.
    for path in (f"/vod/p1/e/10/101.mp4?token={KEY}", f"/vod/p1/m/5.mp4?token={KEY}",
                 f"/vod/p1/e/11/100.mp4?token={KEY}", f"/vod/p1/m/100.mp4?token={KEY}"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _open(srv, path)
        assert e.value.code == 404, path
    assert looked == [] and files.opened == 0
    # Another export's key: its own titles alone.
    other = "o" * 32
    host.strm_keys = lambda: {EXPORT: strm_served.key_hash(KEY), "f" * 16: strm_served.key_hash(other)}
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={other}")
    assert e.value.code == 404
    # A real export: what it writes is what opens, and a later one without
    # a title stops serving it.
    folder = tmp_path / "strm"
    folder.mkdir()

    def export():
        return se.Export(str(folder), "p1", client, _addr, _keep, cats=["1"], pause=0,
                         export=(EXPORT, KEY),
                         known=strm_served.known(host.titles, str(folder), EXPORT).get("p1", set()),
                         saved=lambda mine: strm_served.record(
                             host.titles, EXPORT, str(folder), "p1", mine, EXPORT)).run()
    export()
    assert strm_served.read_titles(host.titles)[EXPORT]["p1"] == {
        ("m", "1"), ("m", "3"), ("m", "4"), ("e", "10", "100"), ("e", "10", "101"), ("e", "10", "200")}
    assert _open(srv, f"/vod/p1/e/10/101.mp4?token={KEY}").read() == files.body
    client.films = [f for f in client.films if f["stream_id"] != 1]
    time.sleep(0.01)
    export()
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert e.value.code == 404
    # Forgotten: the keys alone - what the exports wrote stays on record,
    # and opens nothing under a key no longer kept.
    from PyQt6.QtCore import QSettings
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    strm_served.keep_key(s, EXPORT, KEY)
    before = strm_served.read_titles(host.titles)
    strm_served.forget(s, host.titles)
    assert strm_served.read_keys(s) == {} and strm_served.read_titles(host.titles) == before
    host.strm_keys = lambda: strm_served.read_keys(s)
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/3.mp4?token={KEY}")
    assert e.value.code == 401


def test_what_the_exports_wrote_is_read_as_from_outside(tmp_path):
    from dopeiptv.core import strm_served
    path = str(tmp_path / strm_served.TITLES)
    strm_served.record(path, "a" * 16, "/media/a", "p1", {("m", "1"), ("e", "2", "3")})
    strm_served.record(path, "a" * 16, "/media/a", "p2", set())
    strm_served.record(path, "b" * 16, "/media/b", "p1", {("m", "9")})
    assert strm_served.read_titles(path) == {"a" * 16: {"p1": {("m", "1"), ("e", "2", "3")}},
                                             "b" * 16: {"p1": {("m", "9")}}}
    if os.name == "posix":
        assert os.stat(path).st_mode & 0o777 == 0o600
    # Exactly what it wrote now; the oldest exports let go past the most kept.
    strm_served.record(path, "b" * 16, "/media/b", "p1", {("m", "8")})
    for n in range(strm_served.EXPORTS_MAX - 1):
        strm_served.record(path, f"{n:016x}", f"/media/{n}", "p1", {("m", "5")})
    got = strm_served.read_titles(path)
    assert len(got) == strm_served.EXPORTS_MAX and "a" * 16 not in got
    assert got["b" * 16] == {"p1": {("m", "8")}}
    served = strm_served.Served(path)
    assert served.wrote("b" * 16, "p1", ("m", "8")) and not served.wrote("b" * 16, "p1", ("m", "1"))
    assert not served.wrote("a" * 16, "p1", ("m", "1"))
    seed = json.dumps({"version": 1, "exports": {"a" * 16: {"p1": {"m": ["1", "2"], "e": {"10": ["100"]}}}}})

    def target(text: str) -> object:
        with open(path, "w", encoding="utf-8", errors="surrogatepass") as fh:
            fh.write(text)
        got = strm_served.read_titles(path)
        for eid, sources in got.items():
            assert re.fullmatch(r"[0-9a-f]{16}", eid)
            for pid, titles in sources.items():
                assert isinstance(pid, str) and 0 < len(pid) <= 128
                for t in titles:
                    assert t[0] in ("m", "e") and len(t) == (2 if t[0] == "m" else 3)
                    assert all(re.fullmatch(r"[0-9A-Za-z_-]{1,40}", x) for x in t[1:])
        return got
    fz.fuzz("strm-titles", target, lambda rng: fz.mutate_text(rng, seed, tokens=(
        '"', "[", "]", "{", "}", ",", ":", "null", "1e999", "../", "\x00", "a" * 16)),
        seeds=[seed], allowed=(UnicodeEncodeError,))
    for bad in ("", "[]", "{", '{"exports": []}', "[" * 100000):
        with open(path, "w") as fh:
            fh.write(bad)
        assert strm_served.read_titles(path) == {}


def test_a_title_is_one_connection_counted_and_the_apps_own_viewing_wins(vod_server):
    srv, host, files = vod_server
    r = _open(srv, f"/vod/p1/m/3.mp4?token={KEY}")       # holds on after its first bytes
    assert r.read(1000)
    deadline = time.monotonic() + 5
    while srv.restream.in_use("p1") != 1 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert srv.restream.in_use("p1") == 1 and srv.restream.status()["channels"][0]["state"] == "file"
    # The account's one connection is taken: another title waits.
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert e.value.code == 503
    # Not let go for a scheduled recording; for the app's own viewing, at once.
    assert srv.restream.make_room("p1", 1, idle_only=True) == 0
    assert srv.restream.make_room("p1", 1) == 1
    assert srv.restream.in_use("p1") == 0
    host.app = 1                                    # the app holds it now
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert e.value.code == 503


_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication, QCheckBox, QDialog, QPushButton

from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers import client as client_mod
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import file_pick, message_box
from dopeiptv.ui.main_window import MainWindow
from tests.test_strm_export import _Client

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(s)
pid = store.add({"name": "Home", "kind": "xtream", "server": "http://x.invalid",
                 "username": "u", "password": "p"})["id"]
from dopeiptv.core.stores import CategoryOverrides
CategoryOverrides(s, f"category_overrides_{pid}").update("vod", "9", hidden=True)
w = MainWindow(DemoClient(), s, store)
client_mod.make_client = lambda pl: _Client()
out = os.path.join(tmp, "out")
os.mkdir(out)
asked, opened = [], []

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidget
from dopeiptv.core import strm_export
strm_export.SERIES_PAUSE_S = 0.05
tick = [["1"]]

def dialog(self):
    if self.windowTitle() == tr("strm_title"):
        boxes = [b for b in self.findChildren(QCheckBox)]
        assert [b.text() for b in boxes] == [tr("nav_movies")]
        cats = self.findChild(QListWidget, "strmCategories")
        deadline = time.monotonic() + 10
        # The categories read on a worker; none ticked.
        while time.monotonic() < deadline and not (cats.count() and cats.item(0).data(Qt.ItemDataRole.UserRole)):
            app.processEvents()
            time.sleep(0.02)
        items = [cats.item(i) for i in range(cats.count())]
        assert [i.text() for i in items] == ["Shows"], [i.text() for i in items]
        assert all(i.checkState() == Qt.CheckState.Unchecked for i in items) or tick[0] is None
        for i in items:
            if tick[0] and i.data(Qt.ItemDataRole.UserRole) in tick[0]:
                i.setCheckState(Qt.CheckState.Checked)
        return 1
    return 0
QDialog.exec = dialog
answer = [2]
message_box.choose = lambda parent, title, text, options, **k: (asked.append(text), answer[0])[1]
file_pick.folder = lambda parent, title, start="": out
told = []
message_box.information = lambda parent, title, text, **k: told.append(text)
# Server mode off: said, and its setting offered first.
w._strm_export(None, lambda: opened.append(1))
assert asked == [tr("strm_server_off")] and opened == [1] and not os.listdir(out)
# Export anyway: the files written on a worker, the notice ended.
answer[0] = 1
w._strm_export(None, lambda: opened.append(1))
deadline = time.monotonic() + 20
while w._strm_job is not None and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.02)
assert w._strm_job is None
written = sorted(os.listdir(os.path.join(out, "Movies")))
assert "Inception (2010)" in written and "Hidden film" not in " ".join(written), written
assert sorted(os.listdir(os.path.join(out, "Shows"))) == ["The Show"]
assert w._strm_pending() is None
assert os.path.exists(os.path.join(out, ".dopeiptv-strm.json"))
text = open(os.path.join(out, "Movies", "Inception (2010)", "Inception (2010).strm")).read()
assert "/vod/" in text and "token=" in text and "x.invalid" not in text, text
# Said once that whoever reads the files can play them; the key the files'
# own - in the settings as its hash alone.
import json, re
from dopeiptv.core import strm_export, strm_served
from dopeiptv.services.home_server import K_TOKEN
assert told == [tr("strm_key_note")], told
key = re.search(r"token=([A-Za-z0-9_-]+)", text).group(1)
eid, held = strm_export.read_export(out)
assert held == key and len(key) >= 32 and key != str(s.value(K_TOKEN, "") or "")
assert strm_served.read_keys(s) == {eid: strm_served.key_hash(key)}
# What it wrote is what server mode opens under that key, beside the settings.
titles = strm_served.read_titles(strm_served.path_for(s))
assert titles[eid][pid] == {("m", "1"), ("m", "3"), ("m", "4"), ("e", "10", "100"), ("e", "10", "101"),
                            ("e", "10", "200")}, titles
s.sync()
assert key not in open(s.fileName()).read()
def export():
    w._strm_export(None, lambda: opened.append(1))
    deadline = time.monotonic() + 20
    while w._strm_job is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    assert w._strm_job is None
    return open(os.path.join(out, "Movies", "Inception (2010)", "Inception (2010).strm")).read()
# A later export keeps the key, so the files go on working; not said again.
assert key in export() and told == [tr("strm_key_note")]
assert strm_served.read_keys(s) == {eid: strm_served.key_hash(key)}
# Forgotten: the next export writes a new key.
strm_served.forget(s)
assert strm_served.read_keys(s) == {}
again = export()
assert key not in again
new_eid, new_key = strm_export.read_export(out)
assert new_key in again and strm_served.read_keys(s) == {new_eid: strm_served.key_hash(new_key)}
# The record of the folder comes under the new key's export, the old one gone.
titles = strm_served.read_titles(strm_served.path_for(s))
assert set(titles) == {new_eid} and len(titles[new_eid][pid]) == 6, titles
# Nerd > Boxes and lists has the card and its button.
from dopeiptv.ui.settings_ui import SettingsShell
s.setValue("nerd_enabled", "true")
seen = []
def settings(self):
    shell = self.findChild(SettingsShell)
    shell.show_page("nerd_boxes")
    seen.extend(b.text() for b in self.findChildren(QPushButton))
    return 1
QDialog.exec = settings
w.open_settings()
assert tr("strm_export_btn") in seen, seen
# Server mode's settings forget the files' key: every file stops working.
assert strm_served.read_keys(s)
message_box.confirm = lambda *a, **k: True
def forget(self):
    shell = self.findChild(SettingsShell)
    shell.show_page("nerd_serve")
    btn = [b for b in self.findChildren(QPushButton) if b.text() == tr("strm_forget_yes")]
    assert len(btn) == 1, [b.text() for b in self.findChildren(QPushButton)]
    btn[0].click()
    return 1
QDialog.exec = forget
w.open_settings()
assert strm_served.read_keys(s) == {} and told[-1] == tr("strm_forgotten")
# The keys alone: what the exports wrote stays on record.
assert strm_served.read_titles(strm_served.path_for(s)) == titles
# Series paced and carried on: closed during one, the next start carries on.
from dopeiptv.ui.notices import hub_of
from tests.test_strm_export import _Counting
many = _Counting()
client_mod.make_client = lambda pl: many
strm_export.SERIES_PAUSE_S = 0.4
QDialog.exec = dialog
def run_until(test, secs=20):
    deadline = time.monotonic() + secs
    while not test() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    assert test()
for name in ("out2", "out3"):
    os.mkdir(os.path.join(tmp, name))
file_pick.folder = lambda parent, title, start="": os.path.join(tmp, "out2")
w._strm_export(None, lambda: opened.append(1))
run_until(lambda: w._strm_export_now is not None and w._strm_export_now.result.series_done >= 2)
w._strm_close()
run_until(lambda: w._strm_job is None)
assert w._strm_pending() == (os.path.join(tmp, "out2"), pid)
rnd = strm_export.round_of(os.path.join(tmp, "out2"), pid)
assert rnd is not None and not rnd.complete and 2 <= len(rnd.done) < 5, rnd
w._strm_resume()
run_until(lambda: w._strm_job is None)
assert strm_export.round_of(os.path.join(tmp, "out2"), pid).complete and w._strm_pending() is None
assert len(many.asked) == 5 and len(set(many.asked)) == 5 and many.most == 1, many.asked
# Cancel in the notices: not carried on by itself.
file_pick.folder = lambda parent, title, start="": os.path.join(tmp, "out3")
w._strm_export(None, lambda: opened.append(1))
run_until(lambda: w._strm_export_now is not None and w._strm_export_now.result.series_done >= 1)
hub_of(w).request_cancel([w._strm_job.token])
run_until(lambda: w._strm_job is None)
assert w._strm_pending() is None
assert not strm_export.round_of(os.path.join(tmp, "out3"), pid).complete
print("STRM_OK", flush=True)
"""


def test_the_page_forgets_the_files_key(vod_server):
    import json as _json
    srv, host, _files = vod_server
    gone = []
    host.forget_strm = lambda: gone.append(1)
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/forget_strm", data=b"{}",
                                 method="POST", headers={"X-Dopeiptv-Token": TOKEN,
                                                         "Content-Type": "application/json"})
    assert _json.loads(OPENER.open(req, timeout=5).read())["ok"] and gone == [1]
    # The files' key does not open the page's API.
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/forget_strm", data=b"{}",
                                 method="POST", headers={"X-Dopeiptv-Token": KEY})
    with pytest.raises(urllib.error.HTTPError) as e:
        OPENER.open(req, timeout=5)
    assert e.value.code == 401 and gone == [1]
    from dopeiptv.core import server_page
    assert 'api("api/forget_strm"' in open(server_page.__file__).read()


def test_a_key_is_found_by_its_hash_alone_in_constant_time():
    from dopeiptv.core import home_gate, strm_served
    key = strm_served.new_key()
    assert len(key) >= 32 and strm_served.valid_key(key)
    hashes = {"a" * 16: strm_served.key_hash("other-" + "x" * 30), "b" * 16: strm_served.key_hash(key)}
    assert home_gate.hashed_token(key, hashes) == "b" * 16
    assert home_gate.hashed_token("", hashes) is None
    assert home_gate.hashed_token(key[:-1], hashes) is None
    assert home_gate.hashed_token(strm_served.key_hash(key), hashes) is None    # the hash opens nothing
    assert home_gate.hashed_token(key, {"c" * 16: "not hex"}) is None


def test_the_settings_keep_the_keys_as_hashes_at_most_their_number(tmp_path):
    from PyQt6.QtCore import QSettings
    from dopeiptv.core import strm_served
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    keys = []
    for i in range(strm_served.KEYS_MAX + 3):
        k = strm_served.new_key()
        keys.append((f"{i:016x}", k))
        strm_served.keep_key(s, f"{i:016x}", k)
    kept = strm_served.read_keys(s)
    assert len(kept) == strm_served.KEYS_MAX and "0" * 16 not in kept    # the oldest let go
    eid, k = keys[-1]
    assert strm_served.key_for(s, eid, k) and not strm_served.key_for(s, eid, keys[-2][1])
    assert not strm_served.key_for(s, keys[0][0], keys[0][1])
    s.sync()
    text = open(s.fileName()).read()
    assert not any(k in text for _e, k in keys)
    for bad in ("x", "[]", '{"zz": "1"}', '{"0123456789abcdef": 5}', "{" * 5000):
        s.setValue(strm_served.KEYS, bad)
        assert strm_served.read_keys(s) == {}
    strm_served.keep_key(s, eid, k)
    strm_served.forget(s)
    assert strm_served.read_keys(s) == {} and not strm_served.key_for(s, eid, k)


def test_an_export_folder_says_its_key_as_read_from_outside(tmp_path):
    import json as _json
    m = tmp_path / se.MANIFEST
    assert se.read_export(str(tmp_path)) is None
    for bad in ("x", "[]", _json.dumps({"export": "x"}), _json.dumps({"export": {"id": "z", "key": "k"}}),
                _json.dumps({"export": {"id": "0123456789abcdef", "key": "short"}}), "[" * 100000):
        m.write_text(bad)
        assert se.read_export(str(tmp_path)) is None, bad
    m.write_text(_json.dumps({"export": {"id": "0123456789abcdef", "key": KEY}}))
    assert se.read_export(str(tmp_path)) == ("0123456789abcdef", KEY)


def test_the_window_exports_from_nerd_boxes_and_lists():
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for _attempt in (1, 2):
        out = subprocess.run([sys.executable, "-c", _CHILD], cwd=root, env=env,
                             capture_output=True, text=True, timeout=180)
        if "STRM_OK" in out.stdout:
            return
        if "AssertionError" in out.stderr:
            break
    raise AssertionError(out.stdout + out.stderr[-4000:])


def test_film_names_and_episodes_read_as_from_outside():
    assert se.film_name({"name": "A (2001)", "year": "2001"}) == "A (2001)"
    assert se.film_name({"name": "CON"}) != "CON"                      # a Windows device name
    assert se.ext_of({"container_extension": "../x"}) == "mp4"
    assert se.episodes_of({"episodes": [[{"id": "1", "episode_num": 2, "season": 3}]]}) == \
        [(3, 2, {"id": "1", "episode_num": 2, "season": 3})]
    for bad in (None, [], {"episodes": "x"}, {"episodes": {"1": "x"}}, {"episodes": {"1": [1, None]}}):
        assert se.episodes_of(bad) == []
    rng = random.Random(1)
    for _ in range(200):
        name = se.film_name({"name": fz.mutate_text(rng, "Some / film: name?", 3)})
        assert name and "/" not in name and "\\" not in name


def test_no_backup_carries_the_files_keys():
    from dopeiptv.core import backup, strm_served
    assert strm_served.KEYS in backup._LEFT_OUT


class _Counting(_Client):
    """Counts the requests in flight: never more than one at a time."""

    def __init__(self) -> None:
        super().__init__()
        self.series = [{"series_id": i, "name": f"S{i}", "category_id": "1" if i < 25 else "2"}
                       for i in range(20, 30)]
        self.infos = {str(i): {"episodes": {"1": [{"id": str(i * 10), "episode_num": 1}]}}
                      for i in range(20, 30)}
        self.fail = set()
        self.asked: list[str] = []
        self.lists = 0
        self.flight = self.most = 0
        self.lock = threading.Lock()

    def _request(self) -> None:
        with self.lock:
            self.flight += 1
            self.most = max(self.most, self.flight)
        time.sleep(0.001)
        with self.lock:
            self.flight -= 1

    def vod_streams(self, _cat=None):
        self._request()
        return super().vod_streams(_cat)

    def series_list(self, _cat=None):
        self._request()
        self.lists += 1
        return super().series_list(_cat)

    def series_info(self, sid):
        self._request()
        self.asked.append(str(sid))
        return super().series_info(sid)


def _shows(root):
    return sorted({k.split("/")[1] for k in _files(root) if k.startswith("Shows/")})


def test_films_at_once_then_series_one_every_two_seconds_carried_on_where_it_stopped(tmp_path):
    c = _Counting()
    waits, films_first = [], []
    holder = {}

    def wait(secs):
        waits.append(secs)
        films_first.append((tmp_path / "Movies" / "Inception (2010)" / "Inception (2010).strm").exists()
                           and "Movies/Inception (2010)/Inception (2010).strm"
                           in json.loads((tmp_path / se.MANIFEST).read_text())["sources"]["p1"]["films"])
        if len(c.asked) == 3:
            holder["e"].cancel()
    holder["e"] = se.Export(str(tmp_path), "p1", c, _addr, _keep, cats=["1"], wait=wait,
                            export=(EXPORT, KEY))
    with pytest.raises(se.Cancelled):
        holder["e"].run()
    # The films written - and noted - before a series is asked; one series
    # every two seconds.
    assert se.SERIES_PAUSE_S == 2.0 and set(waits) == {2.0} and all(films_first) and len(waits) == 4
    assert c.asked == ["20", "21", "22"] and _shows(tmp_path) == ["S20", "S21", "S22"]
    rnd = se.round_of(str(tmp_path), "p1")
    assert rnd is not None and rnd.cats == ["1"] and rnd.done == {"20", "21", "22"} and not rnd.complete
    # A later export with nothing ticked carries the round on where it stopped.
    c.asked.clear()
    got = se.Export(str(tmp_path), "p1", c, _addr, _keep, films=False, wait=lambda s: None).run()
    assert c.asked == ["23", "24"] and got.complete and (got.series_done, got.series_total) == (5, 5)
    assert _shows(tmp_path) == ["S20", "S21", "S22", "S23", "S24"]
    assert se.round_of(str(tmp_path), "p1").complete
    # Nothing ticked once it is done: the series stay as they are, nothing asked.
    c.asked.clear()
    lists = c.lists
    got = se.Export(str(tmp_path), "p1", c, _addr, _keep, films=False).run()
    assert c.asked == [] and c.lists == lists and got.complete is None and len(_shows(tmp_path)) == 5
    # Another category ticked: its series asked, the first one's removed once the round ends.
    got = se.Export(str(tmp_path), "p1", c, _addr, _keep, films=False, cats=["2"],
                    wait=lambda s: None).run()
    assert c.asked == ["25", "26", "27", "28", "29"] and got.complete
    assert _shows(tmp_path) == ["S25", "S26", "S27", "S28", "S29"]
    # Never more than one request to the provider at a time.
    assert c.most == 1


def test_a_new_key_reaches_the_series_without_asking_the_provider_again(tmp_path):
    c = _Counting()
    se.Export(str(tmp_path), "p1", c, _addr, _keep, cats=["1"], pause=0).run()
    c.asked.clear()

    def new(kind, ident, ext, sid):
        return vs.address(BASE, "n" * 32, "p1", kind, ident, ext, sid)
    # Movies unticked: the films stay as they are - but for their address,
    # which would open nothing under a key no longer kept.
    got = se.Export(str(tmp_path), "p1", c, new, _keep, films=False).run()
    files = _files(tmp_path)
    assert c.asked == [] and got.written == 8
    assert all("n" * 32 in t for k, t in files.items() if k != se.MANIFEST)
    got = se.Export(str(tmp_path), "p1", c, new, _keep).run()
    assert all("n" * 32 in t for k, t in _files(tmp_path).items() if k != se.MANIFEST)
