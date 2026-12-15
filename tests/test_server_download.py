"""Downloading a file of the paired home server's library to this computer
(docs/design/server-api.md 19.4): the server's file route - the original
bytes whole or from where a cut download stopped, Content-Length, only with
the right to watch, a kids device only its own folders, a file by its id
and never a path, a read ended once the device is revoked
(services/server_library.still_yours) - and the desktop's side
(core/server_download.py, core/downloads.py, ui/mw_downloads.py): a job
of the server's library downloaded over the pinned link, carried on with
Range, its sidecar with no address, no token and no path, one at a time,
nothing while viewing privately, never from another server, a kids
pairing or profile or one without the right to watch, and the server's no
ending it at once."""
from __future__ import annotations

import http.client
import io
import json
import os
import random
import threading
import time
from dataclasses import replace
from urllib.parse import quote

import pytest

from dopeiptv.core import downloads as dl
from dopeiptv.core import privacy
from dopeiptv.core import server_download as sdl
from dopeiptv.core import server_link as sl
from dopeiptv.services import server_rec
from tests import test_server_api as base
from tests.test_server_api import Client, _Conn, _pair
from tests.test_server_library import PNG, _get, _share, _walked
from tests.test_server_link_library import _paired

served = base.served

MKV = b"\x1a\x45\xdf\xa3" + random.Random(5).randbytes(600 * 1024)
MP4 = b"\x00\x00\x00\x20ftypisom" + random.Random(6).randbytes(200 * 1024)
FILE = "/api/v1/library/items/{}/file"


class Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


@pytest.fixture(autouse=True)
def _not_private():
    privacy.set_private(False)
    yield
    privacy.set_private(False)


@pytest.fixture
def lib(served, tmp_path):
    """A film with its poster and NFO for everyone, a show's episode in a
    folder also for kids."""
    _home, api, _host, settings = served
    media, kids = tmp_path / "media", tmp_path / "kids"
    film = media / "Heat (1995)"
    film.mkdir(parents=True)
    (film / "Heat.1995.mkv").write_bytes(MKV)
    (film / "poster.png").write_bytes(PNG)
    (film / "Heat.1995.nfo").write_text(
        "<movie><title>Heat</title><year>1995</year><plot>A crew of thieves.</plot></movie>")
    show = kids / "Bluey" / "Season 1"
    show.mkdir(parents=True)
    (show / "Bluey.S01E01.Magic.Xylophone.mp4").write_bytes(MP4)
    _share(settings, (media, False), (kids, True))
    _walked(api, lambda snap: len(snap.films) == 1 and len(snap.series) == 1)
    return api, settings, media


def _ids(api, token) -> tuple[str, str]:
    c = Client(api, token)
    heat = c.call("GET", "/api/v1/library/films")[2]["items"][0]["id"]
    bluey = c.call("GET", "/api/v1/library/series")[2]["items"][0]["id"]
    ep = c.call("GET", f"/api/v1/library/series/{bluey}")[2]["seasons_list"][0]["episodes"][0]
    return heat, ep["id"]


def _until(cond, secs: float = 20.0) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _manager(tmp_path, paired_now, **kw) -> tuple[dl.Downloads, Settings]:
    s = Settings({dl.DIR_KEY: str(tmp_path / "Downloads")})
    m = dl.Downloads(s, gated=False, free=lambda _p: 10 ** 13,
                     server=sdl.Library(paired_now), **kw)
    return m, s


# -- the server's route ------------------------------------------------------------------------

def test_the_file_goes_whole_or_from_where_a_cut_download_stopped(lib):
    api, _s, _m = lib
    token, _d = _pair(api, "watch")
    heat, _ep = _ids(api, token)
    status, headers, body = _get(api, token, FILE.format(heat))
    assert status == 200 and body == MKV
    assert headers["Content-Length"] == str(len(MKV)) and headers["Accept-Ranges"] == "bytes"
    status, headers, body = _get(api, token, FILE.format(heat), {"Range": "bytes=1000-"})
    assert status == 206 and body == MKV[1000:]
    assert headers["Content-Range"] == f"bytes 1000-{len(MKV) - 1}/{len(MKV)}"
    assert headers["Content-Length"] == str(len(MKV) - 1000)
    status, headers, _b = _get(api, token, FILE.format(heat), {"Range": f"bytes={len(MKV)}-"})
    assert status == 416 and headers["Content-Range"] == f"bytes */{len(MKV)}"


def test_the_file_needs_the_right_to_watch_and_a_kids_device_gets_only_its_own(lib):
    api, _s, _m = lib
    token, _d = _pair(api, "watch")
    heat, ep = _ids(api, token)
    _dev, metrics = api.store.add("Grafana", "metrics", ["metrics"], False, "")
    assert _get(api, metrics, FILE.format(heat))[0] == 403
    assert _get(api, "", FILE.format(heat))[0] == 401
    kids, _k = _pair(api, "watch", kids=True, name="Tablet")
    assert _get(api, kids, FILE.format(heat))[0] == 404, "a grown-up's film"
    status, _h, body = _get(api, kids, FILE.format(ep))
    assert status == 200 and body == MP4, "the kids' folder's own"


def test_a_file_is_asked_by_its_id_never_by_a_path(lib, tmp_path):
    api, _s, _m = lib
    token, _d = _pair(api, "watch")
    for path in (FILE.format("l_" + "0" * 20), FILE.format("Heat.1995.mkv"),
                 FILE.format("..%2F..%2Fetc%2Fpasswd"),
                 FILE.format(quote(str(tmp_path / "media" / "Heat (1995)" / "Heat.1995.mkv"),
                                   safe="")),
                 "/api/v1/library/items/../../media/Heat.1995.mkv/file"):
        status, _h, body = _get(api, token, path)
        assert status in (400, 404), (path, status)
        assert MKV[:64] not in body


def test_a_read_ends_once_the_device_is_revoked(lib, monkeypatch):
    api, _s, media = lib
    monkeypatch.setattr(server_rec, "ALIVE_S", 0.05)
    big = media / "Big.2001.mkv"
    with open(big, "wb") as fh:
        fh.write(MKV[:4096])
        fh.truncate(256 * 1024 * 1024)
    _walked(api, lambda snap: len(snap.films) == 2)
    token, did = _pair(api, "watch")
    films = Client(api, token).call("GET", "/api/v1/library/films?sort=name")[2]["items"]
    lid = next(f["id"] for f in films if f["name"] == "Big")
    conn = _Conn(api.port, Client(api).ctx, Client(api).name)
    got = 0
    try:
        conn.request("GET", FILE.format(lid), headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        assert r.status == 200 and int(r.getheader("Content-Length")) == 256 * 1024 * 1024
        got += len(r.read(64 * 1024))
        api.store.revoke(did)
        time.sleep(0.3)
        while True:
            try:
                chunk = r.read(256 * 1024)
            except (http.client.IncompleteRead, OSError):
                break
            if not chunk:
                break
            got += len(chunk)
    finally:
        conn.close()
    assert got < 64 * 1024 * 1024, "the read ended with the pairing, not at the file's end"


# -- the desktop's side ------------------------------------------------------------------------

def test_a_library_file_downloads_whole_over_the_pinned_link(lib, tmp_path):
    api, _s, media = lib
    p = _paired(api)
    heat = sl.library(p)[1][0]
    m, s = _manager(tmp_path, lambda: p)
    try:
        job = m.add("movie", sdl.source_of(p), heat.id, key=f"srvlib:{p.sid}:{heat.id}",
                    title="Heat", ext="mkv", poster="items",
                    meta={"year": "1995", "source_name": "Home server · Home"})
        assert job is not None and job.source == f"home-server:{p.sid}"
        m.save()
        queue = s[dl.QUEUE_KEY]
        for word in (p.token, "127.0.0.1", str(api.port), str(media)):
            assert word not in queue, word
        m.start()
        assert _until(lambda: m.find(sdl.source_of(p), "movie", heat.id) is not None), m.jobs()
        item = m.find(sdl.source_of(p), "movie", heat.id)
        assert open(item.path, "rb").read() == MKV, "the original file, never converted"
        assert item.path.endswith(os.path.join("Movies", "Heat (1995).mkv"))
        assert item.info["plot"] == "A crew of thieves." and item.key == f"srvlib:{p.sid}:{heat.id}"
        assert item.poster and open(item.poster, "rb").read()[:3] == b"\xff\xd8\xff"
        text = open(item.path + dl.SIDECAR, encoding="utf-8").read()
        for word in (p.token, "127.0.0.1", str(api.port), "://", str(media), p.pin.hex(),
                     "Heat.1995.mkv"):
            assert word not in text, (word, text)
        info = json.loads(text)
        assert set(info) <= {"format", "kind", "source", "stream_id", "key", "title", "file",
                             "size", "added", "poster", "series_poster", *dl.SIDECAR_FIELDS}
    finally:
        m.close()


class _Link:
    """server_link.open_library_file as a test holds it: the file from the
    Range asked, the first answer cut short; every call kept."""

    def __init__(self, data: bytes, cut: int = 0, gate: threading.Event | None = None) -> None:
        self.data, self.cut, self.gate = data, cut, gate
        self.calls: list[tuple[str, str]] = []
        self.cuts = 0

    def __call__(self, paired, lid, range_header="", method="GET"):
        self.calls.append((lid, range_header))
        start = int(range_header.split("=", 1)[1].split("-", 1)[0]) if range_header else 0
        body = self.data[start:]
        if self.cut and len(self.calls) == 1:
            body = body[:self.cut]
        headers = {"Content-Type": "video/x-matroska",
                   "Content-Length": str(len(self.data) - start)}
        if start:
            headers["Content-Range"] = f"bytes {start}-{len(self.data) - 1}/{len(self.data)}"
        link = self

        class Body(io.BytesIO):
            def read(self, n=-1):
                if link.gate is not None and lid.endswith("1"):
                    link.gate.wait(10)
                return super().read(n)

        class Conn:
            def cut(self):
                link.cuts += 1

            def close(self):
                pass
        return (206 if start else 200), headers, Body(body), Conn()


PAIRED = sl.Paired("ab" * 16, "Home", "192.168.1.20", 3676, bytes(32), "d_" + "1" * 16,
                   ("watch",), False, token="t" * 43)


def _job(m, lid="l_" + "1" * 20, paired=PAIRED, plot="Plot.", title="Heat"):
    job = m.add("movie", sdl.source_of(paired), lid, key=f"srvlib:{paired.sid}:{lid}",
                title=title, ext="mkv", meta={"plot": plot})
    assert job is not None
    return job


def test_a_cut_download_carries_on_with_range(tmp_path, monkeypatch):
    link = _Link(MKV, cut=100_000)
    monkeypatch.setattr(sl, "open_library_file", link)
    m, _s = _manager(tmp_path, lambda: PAIRED)
    m.start()
    try:
        _job(m)
        assert _until(lambda: m.find(sdl.source_of(PAIRED), "movie", "l_" + "1" * 20)), m.jobs()
        item = m.find(sdl.source_of(PAIRED), "movie", "l_" + "1" * 20)
        assert open(item.path, "rb").read() == MKV
        assert [r for _l, r in link.calls] == ["", "bytes=100000-"]
        assert link.cuts >= 2, "each answer's connection cut as it closes"
    finally:
        m.close()


@pytest.mark.parametrize("now", [None, replace(PAIRED, sid="cd" * 16), replace(PAIRED, kids=True),
                                 replace(PAIRED, scopes=("metrics",))],
                         ids=["unpaired", "another-server", "kids-pairing", "no-watch"])
def test_never_from_another_server_a_kids_pairing_or_one_that_may_not_watch(
        tmp_path, monkeypatch, now):
    link = _Link(MKV)
    monkeypatch.setattr(sl, "open_library_file", link)
    asked: list = []
    monkeypatch.setattr(sl, "library_about", lambda *a: asked.append(a) or {})
    m, _s = _manager(tmp_path, lambda: now)
    m.start()
    try:
        job = _job(m, plot="")
        assert _until(lambda: m.job(job.id).state == dl.FAILED)
        assert m.job(job.id).why == dl.WHY_SERVER
        assert not link.calls and not asked, "nothing asked of any server"
    finally:
        m.close()


def test_the_servers_no_ends_it_at_once(lib, tmp_path, monkeypatch):
    api, _s, _m = lib
    p = _paired(api)
    opened: list = []
    real = sl.open_library_file

    def counted(*a, **k):
        opened.append(a[1])
        return real(*a, **k)
    monkeypatch.setattr(sl, "open_library_file", counted)
    m, _s2 = _manager(tmp_path, lambda: p)
    m.start()
    try:
        gone = _job(m, lid="l_" + "0" * 20, paired=p)
        assert _until(lambda: m.job(gone.id).state == dl.FAILED)
        assert m.job(gone.id).why == dl.WHY_SERVER and opened == ["l_" + "0" * 20], \
            "a file not there: asked once, never again"
        heat = sl.library(p)[1][0]
        api.store.revoke(p.device)
        revoked = _job(m, lid=heat.id, paired=p, plot="")
        assert _until(lambda: m.job(revoked.id).state == dl.FAILED)
        assert m.job(revoked.id).why == dl.WHY_SERVER and len(opened) == 1
    finally:
        m.close()


def test_one_at_a_time_and_nothing_while_viewing_privately(tmp_path, monkeypatch):
    gate = threading.Event()
    link = _Link(MKV, gate=gate)
    monkeypatch.setattr(sl, "open_library_file", link)
    m, _s = _manager(tmp_path, lambda: PAIRED)
    m.start()
    try:
        first = _job(m, lid="l_" + "0" * 19 + "1", title="One")
        second = _job(m, lid="l_" + "0" * 19 + "2", title="Two")
        assert _until(lambda: link.calls)
        time.sleep(0.3)
        assert [lid for lid, _r in link.calls] == [first.stream_id]
        assert m.current().id == first.id and m.job(second.id).state == dl.WAITING
        gate.set()
        assert _until(lambda: not m.jobs()), m.jobs()
        assert [lid for lid, _r in link.calls] == [first.stream_id, second.stream_id]
        privacy.set_private(True)
        assert m.add("movie", sdl.source_of(PAIRED), "l_" + "3" * 20, title="Three") is None
    finally:
        gate.set()
        m.close()


# -- the window's side --------------------------------------------------------------------------

def _window(tmp_path, paired, kids_here=False):
    from dopeiptv.ui import mw_downloads as mwd

    class W(mwd._DownloadsMixin):
        def __init__(self) -> None:
            self.downloads = dl.Downloads(Settings({dl.DIR_KEY: str(tmp_path / "D")}),
                                          free=lambda _p: 10 ** 13)
            self._dl_born = time.monotonic() - 3600
            self._dl_paired = paired
            self.toasts: list[str] = []

        def _hs_paired(self):
            return paired

        def _hs_lib_row(self):
            return None if paired is None or kids_here else ("Home server · Home", "root")

        def _show_toast(self, text, ms=0):
            self.toasts.append(text)

        def _dl_tick(self):
            pass

        def _dl_active(self):
            return "a1b2c3d4"
    return W()


def _rows(sid=PAIRED.sid):
    from dopeiptv.ui.mw_home_library import _HomeLibraryMixin
    film = sl.LibItem("l_" + "1" * 20, "film", "Heat", "1995", 4000, "mkv", False)
    ep = sl.LibItem("l_" + "2" * 20, "episode", "Magic Xylophone", "", 300, "mp4", False,
                    series="s_" + "3" * 20, season=1, episode=1)
    return (_HomeLibraryMixin._hs_lib_file(None, sid, film),
            _HomeLibraryMixin._hs_lib_file(None, sid, ep, "Bluey"))


def test_the_window_queues_a_film_and_an_episode_of_the_paired_server(tmp_path):
    w = _window(tmp_path, PAIRED)
    film, ep = _rows()
    assert w._dl_srv_kind(film) == "movie" and w._dl_srv_kind(ep) == "episode"
    w._dl_title("movie", film)
    w._dl_title("episode", ep)
    jobs = {j.kind: j for j in w.downloads.jobs()}
    f, e = jobs["movie"], jobs["episode"]
    assert f.source == e.source == f"home-server:{PAIRED.sid}"
    assert f.stream_id == "l_" + "1" * 20 and f.key == film["_key"] and f.ext == "mkv"
    assert f.meta["year"] == "1995" and f.meta["source_name"].endswith("Home")
    assert e.meta["series_title"] == "Bluey" and e.meta["season"] == 1
    assert e.meta["episode"] == 1 and e.meta["episode_title"] == "Magic Xylophone"
    assert e.title.startswith("Bluey · ") and e.series_poster == "series"
    assert w._dl_job_for("movie", film).id == f.id, "found again by its row"
    assert w._dl_hold_reason(f) == "", "no provider's connection: nothing to give way to"
    w._dl_paired = None
    f.state = dl.RUNNING
    assert w._dl_hold_reason(f) == "server", "unpaired: the running one stops"
    f.state = dl.WAITING
    assert w._dl_hold_reason(f) == "", "and fails as it starts again"


@pytest.mark.parametrize("case", ["another-server", "kids-profile", "kids-pairing", "private"])
def test_the_window_queues_nothing_it_may_not(tmp_path, case):
    paired = replace(PAIRED, kids=True) if case == "kids-pairing" else PAIRED
    w = _window(tmp_path, paired, kids_here=case == "kids-profile")
    film, _ep = _rows("cd" * 16 if case == "another-server" else PAIRED.sid)
    if case == "private":
        privacy.set_private(True)
    else:
        assert not w._dl_allowed("movie", film) and not w._dl_srv_kind(film)
    w._dl_title("movie", film)
    assert not w.downloads.jobs()
