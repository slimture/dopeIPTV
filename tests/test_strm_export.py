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
    manifest["sources"]["p1"]["files"].remove("Shows/The Show/Season 01/The Show S01E01.strm")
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
    _export(tmp_path, other, pid="p2", series=False)       # the same films from another source
    c.fail = {"11"}
    got = _export(tmp_path, c)
    files = _files(tmp_path)
    assert "Shows/Broken/Season 01/Broken S01E01.strm" in files and got.failed_series == 1
    c.films = []
    _export(tmp_path, c)
    # Source p2's export wrote the films too: they stay.
    assert "Movies/Inception (2010)/Inception (2010).strm" in _files(tmp_path)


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
    assert se.read_manifest(str(root))["p1"]["files"] == {
        ("Shows", "The Show", "Season 02", "The Show S02E01.strm")}


def test_cancelled_writes_nothing():
    stop = se.Export("/nonexistent", "p1", _Client(), _addr, _keep, pause=0)
    stop.cancel()
    with pytest.raises(se.Cancelled):
        stop.plan()


def test_fuzz_the_folders_manifest(tmp_path):
    seed = json.dumps({"app": "dopeIPTV", "version": 1, "sources": {"p1": {
        "files": ["Movies/A (2000)/A (2000).strm", "Shows/S/Season 01/S S01E01.strm"],
        "dirs": ["Movies/A (2000)"]}}})

    def target(text: str) -> object:
        (tmp_path / se.MANIFEST).write_text(text, encoding="utf-8", errors="surrogatepass")
        got = se.read_manifest(str(tmp_path))
        for entry in got.values():
            for parts in entry["files"] | entry["dirs"]:
                assert parts[0] in (se.MOVIES, se.SHOWS)
                assert all(p not in ("", ".", "..") and "/" not in p and "\\" not in p for p in parts)
        return got
    fz.fuzz("strm-manifest", target, lambda rng: fz.mutate_text(rng, seed, tokens=(
        "..", "/", "\\", '"', "[", "]", "{", "}", "\x00", ".strm")), seeds=[seed],
        allowed=(UnicodeEncodeError,))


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
    ep, series = cat.episode("p1", "10", "200")
    assert ep["id"] == "200" and series["series_id"] == 10
    assert cat.episode("p1", "10", "999") is None and cat.episode("p1", "99", "100") is None
    none = vs.Catalogue(lambda pid: c, lambda pid, mode: None, lambda: True)
    assert none.film("p1", "1") is None             # what its lists show not known: nothing


class _Files(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.body = bytes(range(256)) * 2000
        self.opened = 0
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

        def app_use(self, pid):
            return self.app, []

        def app_session(self, pid, sid):
            return None

        def pool(self):
            return self._pool

    pool = DvrPool(tmp_path, 60.0, 10**9, min_free=0)
    host = Host(pool)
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
    for path, code in (("/vod/p1/m/1.mkv", 401), (f"/vod/p1/m/2.mp4?token={KEY}", 404),
                       (f"/vod/p9/m/1.mp4?token={KEY}", 404), (f"/vod/p1/m/4.mp4?token={KEY}", 502),
                       (f"/vod/p1/e/10/999.mp4?token={KEY}", 404)):
        with pytest.raises(urllib.error.HTTPError) as e:
            _open(srv, path)
        assert e.value.code == code, path
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}", {"Sec-Fetch-Site": "cross-site"})
    assert e.value.code == 403
    assert srv.restream.in_use("p1") == 0           # every read let go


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
    # The files' key opens nothing but the titles: no stream, playlist, guide or page.
    for path in (f"/stream/p1/1?token={KEY}", f"/playlist.m3u?token={KEY}", f"/xmltv.xml?token={KEY}",
                 f"/?token={KEY}", f"/api/status?token={KEY}", f"/t/{KEY}/discover.json"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _open(srv, path)
        assert e.value.code in (401, 404), path
    assert _open(srv, "/vod/p1/m/1.mkv", {"X-Dopeiptv-Token": KEY}).status == 200
    # Forgotten: nothing opens.
    _host.strm_keys = lambda: {}
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(srv, f"/vod/p1/m/1.mkv?token={KEY}")
    assert e.value.code == 401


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

def dialog(self):
    if self.windowTitle() == tr("strm_title"):
        boxes = [b for b in self.findChildren(QCheckBox)]
        assert [b.text() for b in boxes] == [tr("nav_movies"), tr("nav_series")]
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
