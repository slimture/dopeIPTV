"""A film's or a series' trailer (providers/metadata.py, ui/mw_detail_media.py):
TMDB's details name its YouTube trailer (the videos the same request
returns, a key of YouTube's own form alone), a title cached before that is
asked once when the trailer is chosen - never while it plays privately or
offline - and the detail form's More offers "Trailer" only where TMDB
knows one, played in the app's player through the web-stream path."""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from dopeiptv.core import offline, privacy
from dopeiptv.providers import metadata
from tests import fuzz_util as fz

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _video(key, kind="Trailer", site="YouTube", official=False):
    return {"key": key, "type": kind, "site": site, "official": official}


def test_the_trailer_is_youtubes_and_an_official_one_first():
    v = {"results": [_video("teaser00001", "Teaser"), _video("vimeo000001", site="Vimeo"),
                     _video("trailer0001"), _video("official001", official=True),
                     _video("clip0000001", "Clip")]}
    assert metadata.trailer_of(v) == "official001"
    v["results"].pop(3)
    assert metadata.trailer_of(v) == "trailer0001"
    assert metadata.trailer_of({"results": [_video("teaser00001", "Teaser")]}) == "teaser00001"
    for bad in (None, [], {"results": "x"}, {"results": [_video("../../etc")]},
                {"results": [_video("a b c d e f")]}, {"results": [_video(5)]},
                {"results": [_video("x" * 200)]}, {"results": [_video("clip0000001", "Clip")]}):
        assert metadata.trailer_of(bad) is None, bad
    assert metadata.trailer_url("official001") == "https://www.youtube.com/watch?v=official001"
    assert metadata.trailer_url("a&list=x") is None


def test_the_details_request_brings_the_videos_and_a_lone_request_asks_them(monkeypatch):
    asked = []

    class _Answer:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    def get(url, params=None, timeout=None):
        asked.append((url, dict(params or {})))
        if url.endswith("/search/movie"):
            return _Answer({"results": [{"id": 5, "title": "Film"}]})
        if url.endswith("/videos"):
            return _Answer({"results": [_video("lonely00001")]})
        return _Answer({"title": "Film", "videos": {"results": [_video("trailer0001")]}})
    monkeypatch.setattr(metadata, "requests", SimpleNamespace(get=get))
    c = metadata.TmdbClient("k")
    d = c.fetch_details("Film", "vod")
    assert d["trailer"] == "trailer0001"
    assert "videos" in asked[-1][1]["append_to_response"].split(",")
    assert c.fetch_details_by_id(5, "series")["trailer"] == "trailer0001"
    assert c.trailer(5, "series") == "lonely00001"
    assert asked[-1][0] == "https://api.themoviedb.org/3/tv/5/videos"
    assert set(asked[-1][1]) == {"api_key"}       # nothing more than the key


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_a_trailer_is_asked_only_when_chosen_and_never_privately(qapp, tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings, QThreadPool
    pool = QThreadPool()
    pool.setMaxThreadCount(1)
    client = MagicMock()
    client.trailer.return_value = "fetched0001"
    r = metadata.PosterResolver(pool, QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat),
                                client)
    r._cache[r._key("Old film", "vod")] = {"tmdb_id": 7}
    r._cache[r._key("New film", "vod")] = {"tmdb_id": 8, "trailer": "known000001"}
    got = []
    assert r.trailer_for("New film", "vod", got.append) and got == ["known000001"]
    assert not r.trailer_for("Unknown", "vod", got.append)
    assert r.trailer_for("Old film", "vod", got.append)
    for _ in range(200):
        pool.waitForDone(20)
        qapp.processEvents()
        if len(got) == 2:
            break
    assert got[-1] == "fetched0001" and client.trailer.call_args.args == (7, "vod")
    assert r._cache[r._key("Old film", "vod")]["trailer"] == "fetched0001"   # kept
    client.trailer.reset_mock()
    r._cache[r._key("Old film", "vod")].pop("trailer")
    monkeypatch.setattr(privacy, "title_private", lambda t: t == "Old film")
    assert not r.trailer_for("Old film", "vod", got.append)
    monkeypatch.setattr(privacy, "title_private", lambda t: False)
    monkeypatch.setattr(offline, "on", lambda: True)
    assert not r.trailer_for("Old film", "vod", got.append)
    assert not client.trailer.called


def test_fuzz_tmdb_videos():
    seeds = ({"results": [_video("official001", official=True), _video("teaser00001", "Teaser")]},
             {"results": []})

    def make(rng):
        import json

        from dopeiptv.core import safe_json
        text = fz.mutate_text(rng, json.dumps(rng.choice(seeds)), tokens=(
            '"YouTube"', '"Trailer"', '"key"', "true", "null", "[", "]", "{", "}"))
        try:
            return safe_json.loads(text)
        except (ValueError, RecursionError):
            return text

    def target(data):
        got = metadata.trailer_of(data)
        assert got is None or metadata.trailer_url(got) is not None
        return got
    fz.fuzz("tmdb-videos", target, make, seeds=list(seeds))


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPoint, QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication, QMenu

from dopeiptv.core import offline, privacy
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow

app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w = MainWindow(DemoClient(), s)

class Resolver:
    asked = []
    def trailer_for(self, title, kind, cb):
        self.asked.append((title, kind))
        cb("fetched0001")
        return True
    def __getattr__(self, name):
        return lambda *a, **k: None
res = Resolver()
w.cover.resolver = res
played, refused, said = [], [], []
w._play_web = lambda url, title=None, item=None, *a: played.append((url, title, item))
w._offline_refused = lambda what: refused.append(what)
w._show_toast = lambda text, ms=0: said.append(text)
film = {"name": "Film", "stream_id": 9, "_kind": "vod"}
w.switch_mode("vod")
w._md_item, w._md_kind, w._md_elsewhere = film, "vod", False
w._detail_name = "Film"
w._tmdb_details = {"tmdb_id": 1, "title": "Film", "trailer": "known000001"}
w._tmdb_asked = ("Film", "vod")

shown = []
QMenu.exec = lambda self, *a: shown.append([x.text() for x in self.actions()])
w._md_more(QPoint(0, 0))
assert shown and shown[-1][-1] == tr("detail_trailer"), shown
# The list's own right click: no trailer there.
w._list_item_menu(-1, film, QPoint(0, 0))
assert tr("detail_trailer") not in shown[-1]

menus = []
def offered():
    m = QMenu()
    menus.append(m)
    w._md_menu_open = True
    try:
        w._md_menu_extras(m)
    finally:
        w._md_menu_open = False
    acts = [a for a in m.actions() if a.text() == tr("detail_trailer")]
    return acts[0] if acts else None

offered().trigger()
assert played[-1][0] == "https://www.youtube.com/watch?v=known000001", played
assert played[-1][2]["_trailer"] and tr("detail_trailer") in played[-1][1]
assert not res.asked                                # nothing asked: TMDB named it

# Cached before TMDB named it: asked once, by what the column asked.
w._tmdb_details = {"tmdb_id": 1, "title": "Film"}
offered().trigger()
assert res.asked == [("Film", "vod")] and played[-1][0].endswith("fetched0001")

# Offline: refused as a web page is, nothing asked.
offline_on = offline.on
offline.on = lambda: True
offered().trigger()
offline.on = offline_on
assert refused == ["a web page"] and len(res.asked) == 1

# None known, TMDB off, a series' episode, a kids profile, private: not offered.
w._tmdb_details = {"tmdb_id": 1, "title": "Film", "trailer": None}
assert offered() is None
w._tmdb_details = {"tmdb_id": 1, "title": "Film", "trailer": "known000001"}
w._md_kind = "episode"
assert offered() is None
w._md_kind = "series"
assert offered() is not None
w._profile_kids = lambda: True
assert offered() is None
del w._profile_kids
title_private = privacy.title_private
privacy.title_private = lambda t: t == "Film"
assert offered() is None
privacy.title_private = title_private
w.cover.resolver = None
assert offered() is None

# A trailer played is not offered to be kept as a web address.
offers = []
w._show_action_toast = lambda *a, **k: offers.append(a)
from dopeiptv.core import ytdlp
found = ytdlp.Found(path="/x", managed=False)
w._web_started(found, "https://www.youtube.com/watch?v=known000001", offer=False)
assert not offers
print("TRAILER_OK", flush=True)
"""


def test_the_detail_forms_more_offers_the_trailer():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for _attempt in (1, 2):
        out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                             capture_output=True, text=True, timeout=180)
        if "TRAILER_OK" in out.stdout:
            return
        if "AssertionError" in out.stderr:
            break
    raise AssertionError(out.stdout + out.stderr[-4000:])
