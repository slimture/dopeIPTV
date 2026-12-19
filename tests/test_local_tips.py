"""One person's in-memory film and series suggestions, without remote data."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from dopeiptv.core.local_tips import picks


def _film(key, genre="Drama", **more):
    return {"stream_id": key, "genre": genre, "name": f"film {key}", **more}


def _movies(rows, fav=None, history=None, resume=None):
    return picks(rows, "vod", fav or [], history or [], resume or [],
                 lambda r: not r.get("hidden"), "home")


def test_no_cross_source_signals_or_suggestions_no_hidden_titles():
    fav = [_film(1)]
    assert not _movies([_film(1, hidden=True), _film(2)], fav)
    assert not _movies([_film(1), _film(2, hidden=True)], fav)
    assert not _movies([_film(1), _film(2, _xs="different")], fav)
    assert not _movies([_film(1), _film(2)], [_film(1, _xs="different")])
    assert not _movies([_film(1), _film(2)], history=[{"_kind": "live", "_key": 1}])
    assert not _movies([_film(1), _film(2)], history=[{"_kind": "movie", "_key": "01"}])
    assert not _movies([_film(1), _film("1"), _film(3)], fav)


def test_current_catalogue_supplies_metadata_exclude_in_progress_and_seen():
    rows = [_film(1), _film(2), _film(3, _played=True), _film(4, _resume_pos=50),
            _film(5), _film(6, "Comedy"), _film(7, "Drama / Crime"), _film(8, "crime")]
    results = _movies(rows, [_film("1", "Crime")], [{"_key": "2", "_kind": "movie"}],
                      [{"stream_id": 5, "_kind": "vod"}])
    tip, = results
    assert (tip.reason, tip.label, tip.row) == ("genre", "Drama", rows[6])
    assert not _movies(rows)


def test_media_server_metadata_without_category_hints_and_no_resumable_titles():
    from dopeiptv.providers.mediaserver import MediaServerClient

    client = MediaServerClient.__new__(MediaServerClient)
    rows = [client._movie_row({"key": str(i), "title": f"Film {i}", "category": "one", "secs": 3600,
                               "genre": "Drama", "director": "June Lee" if i != 3 else "Jo Dean",
                               "pos": 300 if i == 4 else 0}, i, i) for i in range(1, 6)]
    rows[4]["_resume_pos"] = 300
    expected = [(rows[1], "director", "June Lee"), (rows[2], "genre", "Drama")]
    for catalogue in (rows, rows + [_film(6, None, category_id="two", _info=[])]):
        tips = _movies(catalogue, [rows[0]])
        assert [(tip.row, tip.reason, tip.label) for tip in tips] == expected


def test_rank_and_stable_order_with_category_fallback():
    rows = [_film(1, "", category_id=12, director="María"),
            _film(2, "", category_id=12), _film(3, "", category_id=12)]
    assert not _movies(rows, [rows[0]])
    rows.append(_film(4, "", category_id=13, director="Maria"))
    found = _movies(rows, [rows[0]])
    assert [t.row for t in found] == [rows[3], rows[1], rows[2]]
    assert [t.reason for t in found] == ["director", "category", "category"]


def test_episodes_do_not_overweight_a_series():
    rows = [{"series_id": i, "genre": g, "name": str(i)}
            for i, g in enumerate(("Drama", "Crime", "Crime", "Drama", "Drama"), 1)]
    history = [{"_kind": "episode", "_series_ctx": {"series_id": i}} for i in [1] * 8 + [2]]
    result = picks(rows, "series", [], history, [{"_kind": "episode", "_series_ctx": rows[4]}],
                   lambda _: True, "home")
    assert [t.row for t in result] == rows[2:4]


def test_empty_or_malformed_categories_never_recommend_random_titles():
    rows = [_film(1, None), _film(2, [1, 2]), _film(3, "Unknown"), _film({}, "Crime"), None]
    assert not _movies(rows, [rows[0]], [None, {}])
    assert not picks(rows, "live", [], [], [], lambda _: True, "home")


def test_watched_titles_do_not_use_up_the_candidate_limit():
    rows = [_film(i) for i in range(110)]
    got = picks(rows, "vod", [rows[0]], [], [], lambda _: True, "home",
                status=lambda row: "seen" if row["stream_id"] <= 100 else "unseen")
    assert [t.row for t in got] == rows[101:]


def test_profile_guard_and_navigation(tmp_path):
    code = r"""
from pathlib import Path
from types import SimpleNamespace as NS
from PyQt6.QtCore import QSettings, QThreadPool, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QListWidget, QWidget
from dopeiptv.ui import local_tips
from dopeiptv.core import optional_tools, privacy
from dopeiptv.core.stores import WatchedStore
from dopeiptv.services.resume import ResumeStore
app = QApplication([])
w = QWidget()
w.mode = "vod"
w.settings = QSettings(str(Path.home() / "tips.ini"), QSettings.Format.IniFormat)
w.pool = QThreadPool(w)
w._profile_locked = lambda: False
w._profile_kids = lambda: True
w.playlist_store = NS(active_id="one", items=[{"id": "one"}])
assert not local_tips.allowed(w)
w._profile_kids = lambda: False
privacy.set_private(True)
privacy.playback_started("movie", "1")
privacy.set_private(False)
assert not local_tips.allowed(w)
privacy.playback_stopped()
assert local_tips.allowed(w)
for w._current_cat in ("__fav__", "__fav__:Family"):
    assert not local_tips.allowed(w)
    local_tips.show_tips(w)
w._current_cat = None
optional_tools.set_enabled(w.settings, "tips", False)
assert not local_tips.allowed(w)
local_tips.show_tips(w)
optional_tools.set_enabled(w.settings, "tips", True)
assert local_tips.allowed(w)
rows = [dict(stream_id=i, name=str(i), genre="History") for i in range(1, 22)]
w.list_model = NS(items=lambda: rows)
w.parental = NS(session_unlocked=False)
w._fav_locks = lambda: {"secret"}
def favorites(exclude_groups):
    assert set(exclude_groups) == {"secret"}
    return [rows[0]]
w.movie_favs = NS(items=favorites, version=1)
w.history = NS(items=lambda: [], entries=[])
w.resume = ResumeStore(w.settings, "one")
w.watched = WatchedStore(w.settings)
w.tmdb = None
w.watched.mark_movie_local_by_stream(2)
w._catalog_filter = lambda mode: lambda row: row.get("stream_id", row.get("series_id")) != 3
w.overrides = NS(excluded_ids=lambda *a, **k: set())
w.channel_display_name = lambda row: row["name"]
w._item_key = lambda row: row["stream_id"]
chosen = []
w._show_detail = chosen.append
def pick():
    dialog = app.activeModalWidget()
    titles = dialog.findChild(QListWidget)
    if not titles.count():
        QTimer.singleShot(20, pick)
        return
    assert titles.count() == 10
    assert titles.item(0).text().startswith("4\n")
    dialog.accept()
QTimer.singleShot(10, pick)
local_tips.show_tips(w)
assert chosen == [rows[3]]
def change():
    w.playlist_store.active_id = "two"
    app.activeModalWidget().accept()
QTimer.singleShot(30, change)
local_tips.show_tips(w)
assert chosen == [rows[3]]
w.playlist_store.active_id = "one"
# No snapshot to display under Continue watching, but a real position.
w.resume.record("vod", "4", 90, 900)
assert not w.resume.continue_watching()

def act(expected, change):
    def loaded():
        dialog = app.activeModalWidget()
        titles = dialog.findChild(QListWidget)
        if not titles.count():
            QTimer.singleShot(10, loaded)
            return
        assert titles.item(0).text().splitlines()[0] == expected
        change()
        dialog.accept()
    QTimer.singleShot(10, loaded)
    local_tips.show_tips(w)

# Changes made by another device while reading the list cannot open a
# stale suggestion, even before the next timer tick.
act("5", lambda: w.watched.mark_movie_local_by_stream(5))
act("6", lambda: w.resume.record("vod", "6", 90, 900))
assert chosen == [rows[3]]
# Stream-only badges predate per-source marks. Do not suggest something
# that already carries that badge, even when two sources are configured.
w.playlist_store.items.append({"id": "two"})
act("7", lambda: w.watched.mark_movie_local_by_stream(7))
assert chosen == [rows[3]]
w.mode = "series"
rows = [dict(series_id=i, _tmdb_id=100+i, name=str(i), genre="History") for i in range(1,8)]
w.series_favs = w.movie_favs
w._open_series_page = chosen.append
w.watched.mark_show_local(102)
act("4", lambda: None)
assert chosen[-1] is rows[3]
"""
    env = dict(os.environ, HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen")
    subprocess.run([sys.executable, "-c", code], env=env, cwd=Path(__file__).parents[1],
                   timeout=15, check=True)
