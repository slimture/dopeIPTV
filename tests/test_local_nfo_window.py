"""Local files' NFO files in the window (ui/mw_local_nfo.py, ui/mw_local.py,
ui/mw_local_library.py): nothing asked of TMDB about a title playing
privately by any name it goes by - the file name's guess, its NFO's, its
folder's, one its NFO gave it after it began -; the posters asked in one
chain, every answer kept; what the reads bring costs the window's thread
by the rows it changes, not by the library; the kept ones read on the pool
and a share that does not answer waited for a while alone; an episode's NFO
on a file named as a film; the order and a search by what the rows show;
Rescan, Clear library cache and the watcher. Driven on the Local files stub
of tests/test_local_section.py, its pool's jobs run inline."""
from __future__ import annotations

import json
import os
import time

import pytest

from dopeiptv.core import nfo, privacy
from tests.test_local_nfo import (  # noqa: F401 - the fixtures, autouse there and here
    MATRIX, POSTER_ID, _ById, _film, _inline, _no_network, _online, _row, _window)
from tests.test_local_section import _listed, _Stub

GERMAN = b"""<movie><title>Alien - Das unheimliche Wesen</title><year>1979</year>
<uniqueid type="tmdb">348</uniqueid></movie>"""


@pytest.fixture
def private_viewing():
    privacy.set_private(True)
    yield
    privacy.set_private(False)
    privacy.playback_stopped()


def _play_privately(row: dict) -> None:
    """What the window's playback path does: playback_started, then the
    real note_titles with the row played."""
    from dopeiptv.ui.mw_privacy import note_titles
    privacy.playback_started("local", row["_key"])
    note_titles({"title": row["name"], "kind": "local", "key": row["_key"], "item": row})


def _detail_title(row: dict) -> str:
    """The words the column under the video asks TMDB by for *row*."""
    from dopeiptv.ui.mw_detail import _DetailMixin
    return _DetailMixin._media_title_for_tmdb(type("W", (), {"series_ctx": None})(), row)


class _Hit:
    def __init__(self, path: str, folder: str = "sub"):
        self.path, self.is_dir, self.size, self.mtime, self.folder = path, False, 1, 1, folder


# -- H1: private viewing ---------------------------------------------------------------

def test_a_search_hit_carries_its_nfo_and_asks_nothing_about_what_plays_privately(
        tmp_path, private_viewing):
    movies = tmp_path / "Movies"
    path = _film(movies / "sub", "Alien.1979.1080p", GERMAN)
    tm = _ById(ids={348: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, movies, movies / "sub")
    row = _row(w, path)
    assert row["name"] == "Alien - Das unheimliche Wesen (1979)"
    tm.asked.clear()
    _play_privately(row)
    w._local_search_walk(str(movies), "alien")
    hit = next(r for r in w.rendered if r.get("_path") == path)
    assert hit.get("_hit") and hit["_nfo"] == str(movies / "sub" / "Alien.1979.1080p.nfo")
    assert hit["name"] == "Alien - Das unheimliche Wesen (1979)"      # its NFO's, as shown
    assert tm.asked == []


def test_a_row_by_the_file_names_guess_asks_nothing_about_what_plays_privately(
        tmp_path, private_viewing):
    """The row played showed its NFO's title; another row of the same file
    shows the file name's guess - neither its words nor its id go out."""
    movies = tmp_path / "Movies"
    path = _film(movies / "sub", "Alien.1979.1080p", GERMAN)
    tm = _ById(ids={348: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, movies, movies / "sub")
    row = _row(w, path)
    tm.asked.clear()
    _play_privately(row)
    hit = w._local_hit_row(_Hit(path))          # no search's listing: no NFO on it
    assert hit["name"] == "Alien (1979)" and "_nfo" not in hit
    w.all_items = [hit]
    w._local_resolve_posters([hit])
    assert tm.asked == []


def test_the_films_folder_asks_nothing_about_what_plays_privately(tmp_path, private_viewing):
    movies = tmp_path / "Movies"
    folder = movies / "Alien - The Directors Cut (1979)"
    path = _film(folder, "movie", None)
    (folder / "movie.nfo").write_bytes(GERMAN)
    tm = _ById(ids={348: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, movies, folder)
    row = _row(w, path)
    assert row["name"] == "Alien - Das unheimliche Wesen (1979)"
    tm.asked.clear()
    _play_privately(row)
    rows = _listed(w, movies)                   # up a folder: the film's folder's row
    assert "Alien - The Directors Cut (1979)" in rows
    assert tm.asked == []


def test_an_nfo_that_comes_after_a_private_playback_began_adds_its_names(
        tmp_path, monkeypatch, private_viewing):
    movies = tmp_path / "Movies"
    path = _film(movies, "Matrix.1999")
    tm = _ById(ids={603: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    assert w._nfo_ready()
    held = []
    monkeypatch.setattr(w, "_local_run", lambda pool, job, done, fail: held.append((job, done)),
                        raising=False)
    _listed(w, movies)
    row = _row(w, path)
    assert row["name"] == "Matrix (1999)" and held           # its NFO still read
    _play_privately(row)
    assert not privacy.title_private("The Matrix (1999)")
    for job, done in held:
        done(job())
    assert row["name"] == "The Matrix (1999)"
    assert privacy.title_private(_detail_title(row))          # the column asks nothing
    assert privacy.title_private("The Matrix")
    assert tm.asked == []
    # Another playback: what the NFO added goes with the one before.
    privacy.playback_started("local", "/elsewhere.mkv")
    assert not privacy.title_private("The Matrix")


def test_names_are_added_only_to_the_playback_they_are_of(tmp_path, private_viewing):
    privacy.playback_started("local", "/a.mkv")
    privacy.more_titles("/b.mkv", "Not This One")
    assert not privacy.title_private("Not This One")
    privacy.more_titles("/a.mkv", "This One")
    assert privacy.title_private("this one ")
    privacy.set_private(False)
    privacy.playback_stopped()
    privacy.playback_started("local", "/a.mkv")              # not private
    privacy.more_titles("/a.mkv", "Again")
    assert not privacy.title_private("Again")


# -- M1: one chain, every answer kept -------------------------------------------------

def _many_films(root, n):
    root.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (root / f"Film{i:03d}.1999.mkv").write_bytes(b"x")
        (root / f"Film{i:03d}.1999.nfo").write_bytes(
            b"<movie><title>Film %d</title><uniqueid type='tmdb'>%d</uniqueid></movie>"
            % (i, i + 1))


def test_posters_are_asked_in_one_chain_and_every_answer_is_kept(tmp_path, monkeypatch):
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    n = 40
    root = tmp_path / "Movies"
    _many_films(root, n)
    tm = _ById(ids={i + 1: f"https://image.tmdb.org/t/p/w500/{i}.jpg" for i in range(n)})
    w, _ = _window(tmp_path, tm)
    monkeypatch.setattr(_Stub, "_POSTER_BATCH", 7)
    monkeypatch.setattr(_Stub, "NFO_CHUNK", 3)
    held: list = []
    most = [0]

    def run(pool, fn, done, err=None):
        name = getattr(fn, "__qualname__", "")
        if "_poster_batch" in name or "_local_resolve_posters" in name:
            held.append((fn, done))                     # the shared pool: later
            most[0] = max(most[0], len(held))
            return
        try:
            done(fn())
        except Exception as e:      # noqa: BLE001 - as run_async hands it on
            if err:
                err(e)
    monkeypatch.setattr(ml, "run_async", run)
    monkeypatch.setattr(mll, "run_async", run)
    reads = []
    real = _Stub._local_poster_cache
    monkeypatch.setattr(_Stub, "_local_poster_cache",
                        lambda self: (reads.append(1), real(self))[1])
    _listed(w, root)
    reads.clear()
    batches = 0
    while held:
        fn, done = held.pop(0)
        batches += 1
        done(fn())
    assert most[0] == 1                                 # never two at once
    assert sorted(a[1] for a in tm.asked) == list(range(1, n + 1))    # each once
    kept = json.loads(w.settings.value(w.POSTER_KEY, "") or "{}")
    assert len(kept) == n                               # no answer lost
    assert all(str(r["stream_icon"]).startswith("https://image.tmdb.org/") for r in w.rendered)
    assert len(reads) <= batches                        # one read of the kept ones a batch


def test_a_batch_that_fails_lets_the_rows_that_waited_go_on(tmp_path, monkeypatch):
    import dopeiptv.ui.mw_local_library as mll
    w, _ = _window(tmp_path, _ById(ids={1: POSTER_ID, 2: POSTER_ID}))
    rows = [{"_kind": "local", "_key": f"/m/{i}.mkv", "_path": f"/m/{i}.mkv", "name": f"F{i}",
             "_clean_title": f"F{i}", "_year": "", "_tmdb": i, "_tmdb_kind": "vod",
             "stream_icon": ""} for i in (1, 2)]
    w.all_items = rows
    jobs: list = []
    monkeypatch.setattr(mll, "run_async", lambda pool, fn, done, err=None: jobs.append(err))
    w._local_resolve_posters(rows[:1])
    w._local_resolve_posters(rows[1:])                  # waits for the first
    assert len(jobs) == 1
    jobs.pop()(RuntimeError("the pool said no"))
    assert len(jobs) == 1                               # the one that waited goes on


def test_the_frames_wait_for_the_chain_and_cover_the_batch_before(tmp_path, monkeypatch):
    """A batch that hands on to rows with nothing to ask TMDB still has
    frames grabbed for what TMDB could not name - once, at the chain's end."""
    import dopeiptv.ui.mw_local_library as mll
    w, _ = _window(tmp_path, _ById(ids={}))             # TMDB knows none of them
    frames: list = []
    w._local_make_thumbs = lambda rs, _round=0: frames.append(sorted(r["_key"] for r in rs))
    rows = [{"_kind": "local", "_key": f"/m/{i}.mkv", "_path": f"/m/{i}.mkv", "name": f"F{i}",
             "_clean_title": f"F{i}", "_year": "", "_tmdb": i, "_tmdb_kind": "vod",
             "stream_icon": ""} for i in (1, 2)]
    own = {"_kind": "local", "_key": "/m/own.mkv", "_path": "/m/own.mkv", "name": "Own",
           "_clean_title": "Own", "_year": "", "stream_icon": "/m/own.jpg"}
    w.all_items = rows + [own]
    jobs: list = []
    monkeypatch.setattr(mll, "run_async", lambda pool, fn, done, err=None: jobs.append((fn, done)))
    w._local_resolve_posters(rows)
    w._local_resolve_posters([own])                     # waits; nothing of it to ask
    assert len(jobs) == 1 and frames == []
    fn, done = jobs.pop()
    done(fn())
    assert jobs == []
    assert frames == [["/m/1.mkv", "/m/2.mkv"]]         # the batch before's, once
    w._local_resolve_posters([own])                     # later, on its own: its own alone
    assert frames[-1] == []


# -- M2: a chunk costs what it changes ---------------------------------------------------

class _Counting(list):
    walks = 0

    def __iter__(self):
        _Counting.walks += 1
        return super().__iter__()


class _Model:
    def __init__(self):
        self.rows, self.all = [], 0

    def refresh_rows(self, rows):
        self.rows.append(sorted(rows))

    def refresh_all(self):
        self.all += 1


@pytest.mark.parametrize("size", [200, 20_000])
def test_what_a_chunk_brings_never_walks_the_library(tmp_path, monkeypatch, size):
    w, _ = _window(tmp_path, _ById())
    assert w._nfo_ready()
    items = _Counting({"_kind": "local", "_path": f"/lib/F{i}.mkv", "_key": f"/lib/F{i}.mkv",
                       "name": f"F{i} (1999)", "_clean_title": f"F{i}", "_year": "1999",
                       "_filename": f"F{i}", "stream_icon": "/own.jpg",
                       "_nfo": f"/lib/F{i}.nfo"} for i in range(size))
    w.all_items = items
    w.list_model = _Model()
    w._local_lib_shown = (items, w._local_lib_sig(items))
    sigs = []
    monkeypatch.setattr(_Stub, "_local_lib_sig", lambda self, rows: sigs.append(1))
    w._nfo_index()                                       # made once, as a listing does
    asked = []
    monkeypatch.setattr(w, "_local_resolve_posters", lambda rows, _round=0: asked.append(rows),
                        raising=False)
    _Counting.walks = 0
    for at in range(0, 120, 12):
        w._nfo_came({f"/lib/F{i}.nfo": (True, nfo.Nfo(kind=nfo.MOVIE, title=f"T{i}", year=2000))
                     for i in range(at, at + 12)})
    assert _Counting.walks == 0 and sigs == []            # nothing per chunk walks the list
    assert w.list_model.all == 0
    assert sum(len(r) for r in w.list_model.rows) == 120  # those rows alone drawn again
    assert items[5]["name"] == "T5 (2000)" and items[200 - 1]["name"].startswith("F")
    assert sum(len(r) for r in asked) == 120              # their posters asked for once each
    assert w._local_lib_sig_stale                         # the signature at the next slice


def test_the_lists_model_draws_runs_of_rows_again():
    from dopeiptv.ui.channel_list import ChannelListModel
    m = ChannelListModel()
    m.set_items([{"name": str(i)} for i in range(10)], "local")
    seen = []
    m.dataChanged.connect(lambda a, b, *_r: seen.append((a.row(), b.row())))
    m.refresh_rows([7, 2, 3, 3, 4, 99, -1, 9])
    assert seen == [(2, 4), (7, 7), (9, 9)]
    seen.clear()
    m.refresh_rows(range(0, 10, 2))
    assert seen == [(0, 0), (2, 2), (4, 4), (6, 6), (8, 8)]
    seen.clear()
    m.RUNS_MAX = 2
    m.refresh_rows([0, 2, 4])
    assert seen == [(0, 9)]


# -- M3: a name that is not UTF-8 ----------------------------------------------------------

def test_a_name_that_is_not_utf8_is_kept_and_never_stops_the_close(tmp_path):
    root = tmp_path / "Movies"
    root.mkdir()
    d = os.fsencode(str(root))
    with open(os.path.join(d, b"Am\xe9lie.2001.mkv"), "wb") as fh:
        fh.write(b"x")
    with open(os.path.join(d, b"Am\xe9lie.2001.nfo"), "wb") as fh:
        fh.write(b"<movie><title>Amelie</title></movie>")
    w, _ = _window(tmp_path, _ById())
    _listed(w, root)
    assert any(r["name"] == "Amelie (2001)" for r in w.rendered)
    assert w._nfo_cache().dirty
    w._local_close_caches()                              # what closeEvent calls
    kept = nfo.parse_cache((tmp_path / "cache" / "local_nfo.json").read_bytes())
    odd = os.path.join(str(root), os.fsdecode(b"Am\xe9lie.2001.nfo"))
    assert kept[odd].title == "Amelie"


# -- L1: the kept ones read on the pool ------------------------------------------------------

def test_the_kept_ones_are_read_on_the_pool_and_the_rows_wait_for_them(tmp_path, monkeypatch):
    from dopeiptv.core import cache_file
    movies = tmp_path / "Movies"
    path = _film(movies, "Matrix.1999")
    tm = _ById(ids={603: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, movies)
    w._local_close_caches()
    tm2 = _ById(ids={603: POSTER_ID})
    w2, _ = _window(tmp_path, tm2)
    reads = []
    real = cache_file.read
    kept = str(tmp_path / "cache" / "local_nfo.json")
    monkeypatch.setattr(cache_file, "read", lambda p, most: (
        reads.append(p) if p == kept else None, real(p, most))[1])
    held = []
    monkeypatch.setattr(w2, "_local_run",
                        lambda pool, job, done, fail: held.append((job, done)), raising=False)
    _listed(w2, movies)
    row = _row(w2, path)
    assert reads == [] and len(held) == 1                # not on the window's thread
    assert not w2._nfo_ready() and w2._nfo_waits(row)
    assert row["name"] == "Matrix (1999)" and tm2.asked == []      # nothing by the guess
    job, done = held.pop()
    done(job())                                          # the pool's answer
    assert reads and row["name"] == "The Matrix (1999)" and row["stream_icon"] == POSTER_ID
    assert tm2.asked == [("id", 603, "vod")]
    assert held                                          # read again behind, once a run


def test_a_cache_load_that_fails_lets_the_rows_go_on(tmp_path, monkeypatch):
    movies = tmp_path / "Movies"
    path = _film(movies, "Matrix.1999", None)
    w, _ = _window(tmp_path, _ById())
    calls = []

    def run(pool, job, done, fail):
        calls.append(1)
        fail(OSError("no"))
    monkeypatch.setattr(w, "_local_run", run, raising=False)
    w.all_items = [{"_kind": "local", "_path": path, "_key": path, "name": "Matrix (1999)",
                    "_nfo": str(movies / "Matrix.1999.nfo")}]
    assert w._nfo_ready() and calls == [1]
    assert not w._nfo_waits(w.all_items[0]) or w._nfo_in_flight()


# -- L2: a share that does not answer -------------------------------------------------------

def test_a_share_that_does_not_answer_is_waited_for_a_while_alone(tmp_path, monkeypatch):
    import dopeiptv.ui.mw_local_nfo as mln
    movies = tmp_path / "Movies"
    path = _film(movies, "Matrix.1999")
    tm = _ById(ids={603: POSTER_ID}, words={"Matrix": "https://image.tmdb.org/t/p/w500/w.jpg"})
    w, _ = _window(tmp_path, tm)
    assert w._nfo_ready()
    held = []
    monkeypatch.setattr(w, "_local_run", lambda pool, job, done, fail: held.append((job, done)),
                        raising=False)
    started = []
    monkeypatch.setattr(_Stub, "_nfo_wait_watch", lambda self: started.append(1))
    _listed(w, movies)
    row = _row(w, path)
    assert started and w._nfo_waits(row) and tm.asked == []
    now = time.monotonic()
    monkeypatch.setattr(mln.time, "monotonic", lambda: now + w.NFO_WAIT_S + 1)
    w._nfo_overdue()                                     # the timer's look
    assert not w._nfo_waits(row)
    assert tm.asked == [("Matrix", "vod", 1999, True)]   # it went on as a row without one
    for job, done in held:                               # the share answers after all
        done(job())
    assert row["name"] == "The Matrix (1999)"
    assert ("id", 603, "vod") in tm.asked and row["stream_icon"] == POSTER_ID


# -- L4, L5: an episode's NFO -------------------------------------------------------------

def test_an_episodes_nfo_on_a_file_named_as_a_film_makes_it_an_episode(tmp_path):
    movies = tmp_path / "Recorded"
    path = _film(movies, "The.Show.2024.05.01", b"""<episodedetails><title>Finale</title>
        <showtitle>The Show</showtitle><season>2</season><episode>3</episode>
        <uniqueid type="tmdb">99</uniqueid></episodedetails>""")
    tm = _ById(ids={99: POSTER_ID}, words={"The Show": POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, movies)
    row = _row(w, path)
    assert row["name"] == "The Show · S2 E3 · Finale"
    assert row["_episode_of"] == "The Show" and row["_no_scrobble"]
    assert "_tmdb" not in row and row["_clean_title"] == "" and tm.asked == []
    assert _detail_title(row) == "The Show"              # its show asked as a show
    from dopeiptv.ui.mw_local_nfo import apply_nfo
    apply_nfo(row, None)                                 # the NFO gone: a film again
    assert row["name"] == "The Show (2024)" and "_episode_of" not in row
    assert "_no_scrobble" not in row
    apply_nfo(row, nfo.Nfo(kind=nfo.EPISODE, plot="Only a plot."))
    assert row["_episode_of"] == "" and _detail_title(row) == ""   # no show: nothing asked


def test_an_episodes_nfo_that_names_only_its_show_keeps_the_files_episode_title(tmp_path):
    root = tmp_path / "TV" / "30 Rock" / "Season 1"
    path = _film(root, "30.Rock.S01E02.The.Aftermath",
                 b"<episodedetails><showtitle>Thirty Rock</showtitle></episodedetails>")
    w, _ = _window(tmp_path, _ById())
    _listed(w, root)
    assert _row(w, path)["name"] == "Thirty Rock · S1 E2 · The Aftermath"


# -- L6: by what the rows show ---------------------------------------------------------------

def test_the_library_is_in_the_order_of_what_its_rows_show(tmp_path, monkeypatch):
    from dopeiptv.ui.mw_local import _LocalFilesMixin

    class _Real(_Stub):
        _library_cache = _LocalFilesMixin._library_cache
        _save_library_cache = _LocalFilesMixin._save_library_cache

    root = tmp_path / "Lib"
    _film(root / "A.Film.2000", "A.Film.2000", b"<movie><title>Zulu</title></movie>")
    _film(root / "B.Film.2000", "B.Film.2000", b"<movie><title>Alpha</title></movie>")
    monkeypatch.setattr(_Real, "_library_cache_path",
                        lambda self: str(tmp_path / "cache" / "lib.json"))

    def window():
        w = _Real()
        w._nfo_cache_path = lambda: str(tmp_path / "cache" / "local_nfo.json")
        w.tmdb = type("R", (), {"client": _ById()})()
        w.list_model = _Model()
        w.list_model.rowCount = lambda: -1           # laid out each time
        w.settings.setValue("music_art_online", "false")
        w._local_make_thumbs = lambda rows, _round=0: None
        w.settings.setValue("local_view", "series")
        w._current_cat = str(root)
        return w
    w = window()
    w._load_local_items(str(root))
    w._local_close_caches()
    w2 = window()
    assert w2._nfo_ready()
    w2._load_local_items(str(root))
    films = [r["name"] for r in w2.rendered if not r.get("_header")]
    assert films == ["Alpha (2000)", "Zulu (2000)"]
    # Searched, by what a row shows or the file's own words.
    w2.search_text = "zulu"
    w2._local_search_text = lambda: w2.search_text
    w2._load_local_items(str(root))
    assert [r["name"] for r in w2.rendered] == ["Zulu (2000)"]
    w2.search_text = "b film"
    w2._load_local_items(str(root))
    assert [r["name"] for r in w2.rendered] == ["Alpha (2000)"]


# -- L8: Rescan, Clear library cache, the watcher --------------------------------------------

def test_rescan_reads_an_nfo_changed_since_and_one_made_a_link_or_too_large_is_forgotten(
        tmp_path):
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999")
    tm = _ById(ids={603: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, root)
    assert _row(w, path)["name"] == "The Matrix (1999)"
    n = root / "Matrix.1999.nfo"
    n.write_bytes(MATRIX.replace(b"The Matrix", b"Die Matrix"))
    _listed(w, root)
    assert _row(w, path)["name"] == "The Matrix (1999)"       # read this run already
    w._local_rescan()
    assert _row(w, path)["name"] == "Die Matrix (1999)"
    n.unlink()
    n.symlink_to(tmp_path / "elsewhere.nfo")
    (tmp_path / "elsewhere.nfo").write_bytes(MATRIX)
    w._local_rescan()
    row = _row(w, path)
    assert row["name"] == "Matrix (1999)" and "_tmdb" not in row
    n.unlink()
    n.write_bytes(MATRIX)
    w._local_rescan()
    assert _row(w, path)["name"] == "The Matrix (1999)"
    n.write_bytes(MATRIX + b" " * nfo.NFO_MAX)
    w._local_rescan()
    assert _row(w, path)["name"] == "Matrix (1999)"


def test_a_share_away_keeps_what_its_nfo_said(tmp_path, monkeypatch):
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999")
    w, _ = _window(tmp_path, _ById(ids={603: POSTER_ID}))
    _listed(w, root)
    looked = []

    def away(p):
        looked.append(p)
        return nfo.AWAY, None
    monkeypatch.setattr(nfo, "look", away)
    w._local_rescan()
    assert looked and _row(w, path)["name"] == "The Matrix (1999)"
    looked.clear()
    _listed(w, root)                                     # checked: not asked again at once
    assert looked == []


def test_clear_library_cache_forgets_what_the_nfo_files_said(tmp_path):
    root = tmp_path / "Movies"
    _film(root, "Matrix.1999")
    w, _ = _window(tmp_path, _ById(ids={603: POSTER_ID}))
    w._library_cache_path = lambda: str(tmp_path / "cache" / "lib.json")
    _listed(w, root)
    w._local_close_caches()
    kept = tmp_path / "cache" / "local_nfo.json"
    assert kept.exists() and len(w._nfo_cache())
    w._local_clear_library_cache()
    assert not kept.exists() and len(w._nfo_cache()) == 0
    w._nfo_cache_save(now=True)
    assert not kept.exists()                             # nothing written back after it


def _watching(tmp_path):
    from dopeiptv.ui.mw_local_watch import _LocalWatchMixin

    class _W(_LocalWatchMixin, _Stub):
        pass
    w = _W()
    w.tmdb = type("R", (), {"client": _ById(ids={603: POSTER_ID})})()
    w.all_items = []
    w.list_model = _Model()
    w.settings.setValue("music_art_online", "false")
    w._local_make_thumbs = lambda rows, _round=0: None
    w._nfo_cache_path = lambda: str(tmp_path / "cache" / "local_nfo.json")
    return w


def test_the_watcher_reads_an_nfo_written_or_changed_and_one_removed_gives_the_guess_back(
        tmp_path, monkeypatch):
    import dopeiptv.ui.mw_local_watch as mlw
    monkeypatch.setattr(mlw, "run_async", lambda _pool, fn, done, err=None: done(fn()))
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999", None)
    w = _watching(tmp_path)
    _listed(w, root)
    assert _row(w, path)["name"] == "Matrix (1999)"
    target = ("folder", str(root))
    w._lw_target = target
    w._lw_what = lambda: target
    w._lw_started = time.monotonic()
    w._lw_walk_ended = lambda *_a: None
    w._lw, w._lw_plan = None, None
    n = root / "Matrix.1999.nfo"
    n.write_bytes(MATRIX)                               # written beside it since
    w._lw_reread_folder(str(root), target)
    assert _row(w, path)["name"] == "The Matrix (1999)"
    n.write_bytes(MATRIX.replace(b"The Matrix", b"Die Matrix"))
    w._lw_reread_folder(str(root), target)              # changed: read again at once
    assert _row(w, path)["name"] == "Die Matrix (1999)"
    n.unlink()
    w._lw_reread_folder(str(root), target)              # removed: the guess again
    row = _row(w, path)
    assert row["name"] == "Matrix (1999)" and "_nfo" not in row and "_tmdb" not in row
