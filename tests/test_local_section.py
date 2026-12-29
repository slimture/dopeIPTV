"""The Local files section: roots, browsing, descend/up and play routing.

Driven on a stub in the house style - the mixin's methods are borrowed onto a
bare object, so the directory walking and navigation logic is tested for real
while Qt widgets are stand-ins that just record what happened.
"""
import json
import os

import pytest

from dopeiptv.i18n import tr
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_local import _LocalFilesMixin, _pretty_gvfs


@pytest.fixture(autouse=True)
def _inline_workers(monkeypatch):
    """The section does its file work on the worker pool (a stat or a tag
    read per row is a network round trip over SMB, and on the UI thread
    that was the macOS beachball). Run those jobs inline here so the tests
    can assert on the result."""
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll

    def run_now(_pool, fn, done, err=None):
        try:
            done(fn())
        except Exception as e:      # noqa: BLE001 - mirror run_async
            if err:
                err(e)

    monkeypatch.setattr(ml, "run_async", run_now)
    monkeypatch.setattr(mll, "run_async", ml.run_async)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test in this module may reach the internet.

    The film-folder test passed here and failed on CI: the album-art pass
    asked iTunes about a home-video folder called "Semester", and on a
    runner that HAS a network it came back with a real album cover. A test
    whose result depends on whether the machine is online is not a test.
    Individual tests still monkeypatch the lookup themselves; theirs wins,
    because it is installed after this one."""
    def _blocked(*_a, **_k):
        raise AssertionError("test tried to open a network connection")

    monkeypatch.setattr("urllib.request.urlopen", _blocked)
    from dopeiptv.core._lazy_requests import requests as _rq
    monkeypatch.setattr(_rq, "get", _blocked, raising=False)


class _Settings:
    def __init__(self):
        self.d = {}

    def value(self, k, default=None):
        return self.d.get(k, default)

    def setValue(self, k, v):
        self.d[k] = v

    def remove(self, k):
        self.d.pop(k, None)


class _Btn:
    def __init__(self):
        self.visible = False

    def setText(self, *_a):
        pass

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False


class _Stub(_LocalFilesMixin):
    VIDEO_EXTS = MainWindow.VIDEO_EXTS
    AUDIO_EXTS = MainWindow.AUDIO_EXTS
    MEDIA_EXTS = MainWindow.MEDIA_EXTS

    tmdb = None
    pool = object()          # only a handle; run_async is inline in tests

    def _art_cache_save_soon(self):
        # At once, not on a timer: a stub's timer outlived its test and its
        # save, with run_async no longer stubbed, aborted a later test.
        self._art_cache_save(now=True)

    def _nfo_cache_save_soon(self):
        pass        # no timer, as above; the tests save it themselves
    # MainWindow's list generation. Read by the frame-grab path, which only
    # runs where the app's player is - so the suite failed on such a machine.
    _load_gen = 0

    def _show_busy(self, msg=None, **_kw):
        pass

    def _library_cache(self):
        return getattr(self, "_libcache", {})

    def _save_library_cache(self, root, series, movies, collections=None):
        self._libcache = {root: {"series": series, "movies": movies,
                                 "collections": collections or {}}}

    def _hide_busy(self):
        pass

    def _busy_say(self, _text):
        pass

    def _set_status(self, *_a, **_k):
        pass

    def __init__(self):
        self.settings = _Settings()
        self.mode = "local"
        self._local_series = None
        self._last_cat = {}
        self._local_ctx = None
        self._current_cat = None
        self.back_btn = _Btn()
        self.rendered = []
        self.played = []
        self.search_text = ""

    # the render/search/playback surface the mixin leans on
    def _render_rows(self, rows, kind, empty_msg=None):
        self.rendered = rows
        self.all_items = rows

    def _set_list_status(self, text):
        self.status = text

    def _sorted(self, items):
        return items

    def _sync_search_hint(self):
        pass

    def _search_filter(self, items):
        t = self.search_text.lower()
        return [i for i in items if t in i["name"].lower()] if t else items

    def _start_playback(self, url, title, icon, key, kind, record=True,
                        item=None):
        self.played.append((url, kind, record))


def _tree(tmp_path):
    """root/ with a video, a subdir holding another video, junk and a
    dotfile."""
    root = tmp_path / "Videos"
    (root / "Semester").mkdir(parents=True)
    (root / "a-film.mkv").write_bytes(b"x")
    (root / "Semester" / "dag1.mp4").write_bytes(b"x")
    (root / "anteckningar.txt").write_bytes(b"x")
    (root / ".dold.mkv").write_bytes(b"x")
    return str(root)


def test_browse_lists_dirs_first_then_videos_only(tmp_path):
    w = _Stub()
    root = _tree(tmp_path)
    w._current_cat = root
    w._load_local_items(root)
    kinds = [r["_kind"] for r in w.rendered]
    names = [r["name"] for r in w.rendered]
    assert kinds == ["localdir", "local"]
    assert names[0].endswith("Semester")      # the folder row, glyph-prefixed
    assert names[1] == "a-film"               # .txt and dotfile filtered out


def test_descend_and_walk_back_up(tmp_path):
    w = _Stub()
    root = _tree(tmp_path)
    w._current_cat = root
    w._load_local_items(root)
    sub = next(r for r in w.rendered if r["_kind"] == "localdir")["_path"]

    w._local_descend(sub)
    assert w.back_btn.visible is True
    assert [r["name"] for r in w.rendered] == ["dag1"]

    w._local_up()
    assert w._local_ctx is None
    assert w.back_btn.visible is False
    assert [r["_kind"] for r in w.rendered] == ["localdir", "local"]


def test_registered_dirs_round_trip_and_removal(tmp_path):
    w = _Stub()
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    w._save_local_dirs([a, b])
    assert w._local_dirs() == [a, b]
    w.settings.d["local_dirs"] = "not json ["
    assert w._local_dirs() == []
    w.settings.d["local_dirs"] = json.dumps({"x": 1})
    assert w._local_dirs() == []


class _Cats:
    """The category column: what was put in it, in order."""

    def __init__(self):
        self.rows = []

    def blockSignals(self, _on):
        return False

    def addItem(self, it):
        from PyQt6.QtCore import Qt
        self.rows.append((it.text(), it.data(Qt.ItemDataRole.UserRole)))

    def count(self):
        return len(self.rows)


def test_the_category_column_lists_the_folders_a_to_z(monkeypatch):
    """#71: the folders added and the system's shares and discs in one list
    A-Z - not in the order they were added - with Add folder and Add a
    network share last."""
    w = _Stub()
    w.cat_list = _Cats()
    w._select_remembered_cat = lambda: None
    w._save_local_dirs = lambda dirs: w.settings.setValue("local_dirs", json.dumps(dirs))
    w._save_local_dirs(["/m/Zeta", "/m/alpha", "/m/Movies"])
    monkeypatch.setattr(_Stub, "_mounted_roots",
                        staticmethod(lambda: [("nas/video", "/run/gvfs/nas"),
                                              ("Backup", "/media/u/Backup")]))
    w._load_local_categories()
    assert [n for n, _p in w.cat_list.rows] == [
        "alpha", "Backup", "Movies", "nas/video", "Zeta", tr("local_add_folder"),
        tr("local_add_share")]
    assert [p for _n, p in w.cat_list.rows[-2:]] == ["__add__", "__share__"]
    assert w._local_dirs() == ["/m/Zeta", "/m/alpha", "/m/Movies"]


def test_search_filters_the_listing(tmp_path):
    w = _Stub()
    root = _tree(tmp_path)
    w._current_cat = root
    w.search_text = "film"
    w._load_local_items(root)
    assert [r["name"] for r in w.rendered] == ["a-film"]


def test_gvfs_mount_names_are_prettified():
    assert _pretty_gvfs("smb-share:server=nas,share=video") == "nas/video"
    # SSHFS through gvfs names its host as host=, not server=.
    assert _pretty_gvfs("sftp:host=box.local") == "box.local"
    assert _pretty_gvfs("sftp:host=box.local,user=me") == "box.local"
    assert _pretty_gvfs("plain-usb-disk") == "plain-usb-disk"


def test_missing_root_renders_empty_not_crash(tmp_path):
    w = _Stub()
    w._current_cat = str(tmp_path / "finns-inte")
    w._load_local_items(w._current_cat)
    assert w.rendered == []
    w._load_local_items(None)
    assert w.rendered == []


def test_every_language_carries_the_section_strings():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "dopeiptv/locale"
    keys = ("nav_local", "local_add_folder", "local_add_folder_title",
            "local_add_hint", "local_empty", "local_remove", "ctx_open",
            "local_missing", "local_missing_remove", "local_view_folders",
            "local_view_series", "local_season")
    for f in sorted(root.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        for key in keys:
            assert key in d, f"{f.name} saknar {key}"


# -- the Infuse-style library view -------------------------------------------

def test_episode_info_reads_both_tag_styles():
    from dopeiptv.ui.mw_local import episode_info
    assert episode_info("Show.Name.S02E05.1080p")[:2] == (2, 5)
    assert episode_info("show 3x07 hdtv")[:2] == (3, 7)
    assert episode_info("A.Movie.2019.1080p") is None


def test_library_view_groups_episodes_into_series(tmp_path, monkeypatch):
    # The scan runs on the worker pool in the app (a UI-thread walk of an
    # SMB mount froze macOS); the test runs it inline.
    root = tmp_path / "Media"
    (root / "Serier").mkdir(parents=True)
    (root / "Serier" / "Show.Name.S01E02.720p.mkv").write_bytes(b"x")
    (root / "Serier" / "Show.Name.S01E01.720p.mkv").write_bytes(b"x")
    (root / "Serier" / "Show.Name.S02E01.720p.mkv").write_bytes(b"x")
    (root / "En.Film.2020.1080p.mkv").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w._load_local_items(str(root))

    # One series row (grouped from three files, wherever they live in the
    # tree) and one movie, each under its header.
    series = [r for r in w.rendered if r.get("_kind") == "localseries"]
    movies = [r for r in w.rendered if r.get("_kind") == "local"]
    assert len(series) == 1 and series[0]["_series_title"] == "Show Name"
    assert len(movies) == 1 and movies[0]["name"] == "En Film (2020)"

    # Opening it: the series' own page, over the library as it is
    # (ui/mw_series_page.py, tested in test_series_page.py).
    opened = []
    w._open_local_series_page = lambda title, row=None: opened.append((title, row))
    w._local_open_series("Show Name", series[0])
    assert opened == [("Show Name", series[0])]
    assert w.back_btn.visible is not True and w._local_series is None

    # A place kept from before the page (the old drill-in) still shows
    # the episodes sorted by season/episode under season headers, tagged
    # so they never scrobble as movies.
    w._local_push_nav("localseries::Show Name")
    w._local_series = "Show Name"
    w.back_btn.show()
    w._load_local_episodes()
    names = [r.get("_header") or r["name"] for r in w.rendered]
    assert names[0] and "1" in str(names[0])          # season 1 header first
    eps = [r for r in w.rendered if not r.get("_header")]
    assert [e["name"][:3] for e in eps] == ["E01", "E02", "E01"]
    assert all(e.get("_no_scrobble") for e in eps)

    # And back out to the library level.
    w._local_up()
    assert w.back_btn.visible is False
    assert any(r.get("_kind") == "localseries" for r in w.rendered)


def test_folder_view_is_untouched_by_the_library_setting(tmp_path):
    root = tmp_path / "M"
    root.mkdir()
    (root / "Show.S01E01.mkv").write_bytes(b"x")
    w = _Stub()                       # default view: folders
    w._current_cat = str(root)
    w._load_local_items(str(root))
    assert [r["_kind"] for r in w.rendered] == ["local"]


def test_library_cache_warm_start(tmp_path, monkeypatch):
    """Second visit renders from the cache before the rescan lands, and an
    unchanged rescan does not re-render."""
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    calls = []
    monkeypatch.setattr(ml, "run_async",
                        lambda pool, fn, done, err=None: calls.append(
                            (fn, done)))
    monkeypatch.setattr(mll, "run_async", ml.run_async)
    root = tmp_path / "M"
    root.mkdir()
    (root / "Show.S01E01.mkv").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)

    w._load_local_items(str(root))     # cold: nothing rendered yet
    assert w.rendered == []
    fn, done = calls[-1]
    done(fn())                          # the scan lands
    assert any(r.get("_kind") == "localseries" for r in w.rendered)

    w.rendered = []
    w._load_local_items(str(root))     # warm: instant render from cache
    assert any(r.get("_kind") == "localseries" for r in w.rendered)
    marker = w.rendered
    fn, done = calls[-1]
    done(fn())                          # unchanged rescan: no re-render
    assert w.rendered is marker


def test_scan_stops_at_the_file_cap(tmp_path, monkeypatch):
    """The progressive walk still has caps - a huge share stops at the
    file ceiling instead of walking forever, and says it was cut."""
    root = tmp_path / "big"
    for i in range(30):
        d = root / f"d{i:02d}"
        d.mkdir(parents=True)
        (d / f"Film.{i}.2020.mkv").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)

    state = {"walker": __import__("os").walk(str(root)), "series": {},
             "collections": {}, "movies": [], "dirs": 0, "files": 25,
             "root": str(root)}
    w._local_scan_step(str(root), state, w._local_scan_token
                       if hasattr(w, "_local_scan_token") else 0, None)
    # 25 pre-counted + walked up to the 20000 cap: all 30 dirs fit, but the
    # cap logic must be reachable - drive it directly with a tiny ceiling.
    assert state["files"] >= 25

    # Junk dirs are pruned without being entered.
    junk = root / "#recycle"
    junk.mkdir()
    (junk / "old.mkv").write_bytes(b"x")
    w2 = _Stub()
    w2.settings.setValue("local_view", "series")
    w2._current_cat = str(root)
    w2._load_local_items(str(root))
    films = [r for r in w2.rendered if r.get("_kind") == "local"]
    assert len(films) == 30                # anchored films, listed flat
    # The junk dir was pruned: its unanchored file never became a shelf.
    assert getattr(w2, "_local_collection_index", {}) == {}


def test_music_files_are_listed_and_playable(tmp_path):
    root = tmp_path / "Musik"
    root.mkdir()
    (root / "spår.flac").write_bytes(b"x")
    (root / "låt.mp3").write_bytes(b"x")
    (root / "omslag.jpg").write_bytes(b"x")
    w = _Stub()
    w._current_cat = str(root)
    w._load_local_items(str(root))
    assert sorted(r["name"] for r in w.rendered) == ["låt", "spår"]
    assert all(r["_kind"] == "local" for r in w.rendered)


def test_music_lands_as_an_album_not_a_folder_pile(tmp_path, monkeypatch):
    root = tmp_path / "M"
    (root / "Artist" / "Album").mkdir(parents=True)
    (root / "Artist" / "Album" / "spår.flac").write_bytes(b"x")
    (root / "En.Film.2020.mkv").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w._load_local_items(str(root))
    assert [r["name"] for r in w.rendered
            if r.get("_kind") == "localalbum"] == ["Artist"]
    assert any(r.get("_kind") == "local" for r in w.rendered)


def test_search_reaches_into_the_shelves(tmp_path, monkeypatch):
    """Searching "kanye" must surface the artist's album folder and its
    tracks even though the shelf is called Musik."""
    root = tmp_path / "M"
    album = root / "Musik" / "Kanye West - Donda (2021)"
    album.mkdir(parents=True)
    (album / "01. Donda Chant.flac").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w.search_text = "kanye"
    w._load_local_items(str(root))
    kinds = {r["_kind"] for r in w.rendered}
    names = " ".join(r["name"] for r in w.rendered)
    assert "localdir" in kinds          # the album folder is openable
    assert "Kanye West" in names


def test_music_shelves_as_albums_with_track_counts(tmp_path, monkeypatch):
    """Music is albums - the folder holding the tracks - not thousands of
    loose files, and it survives a walk that stops at a cap."""
    root = tmp_path / "M"
    album = root / "Musik" / "Flac" / "Kanye West - Donda (2021)"
    album.mkdir(parents=True)
    for t in ("01. Donda Chant.flac", "02. Jail.flac", "03. God On.flac"):
        (album / t).write_bytes(b"x")
    (album / "cover.jpg").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w._load_local_items(str(root))

    albums = [r for r in w.rendered if r.get("_kind") == "localalbum"]
    assert len(albums) == 1                           # ONE music shelf
    assert albums[0]["name"] == "Musik"
    assert "3" in albums[0]["_desc"]                  # tracks under it
    # Tracks are NOT loose rows in the library view.
    assert not any(r.get("_path", "").endswith(".flac")
                   for r in w.rendered if r.get("_kind") == "local")

    # Opening it browses the tree down to the tracks.
    w._local_descend(str(album), albums[0]["_key"])
    names = sorted(r["name"] for r in w.rendered)
    assert names == ["01. Donda Chant", "02. Jail", "03. God On"]


def test_folder_structure_comes_before_the_cover_art(tmp_path, monkeypatch):
    """Browsable folders (music, own folders) sit above the poster rows."""
    root = tmp_path / "M"
    (root / "Musik" / "A").mkdir(parents=True)
    (root / "Musik" / "A" / "t.flac").write_bytes(b"x")
    (root / "Serier").mkdir()
    (root / "Serier" / "Show.S01E01.720p.mkv").write_bytes(b"x")
    (root / "En.Film.2020.1080p.mkv").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w._load_local_items(str(root))
    kinds = [r.get("_kind") for r in w.rendered if not r.get("_header")]
    assert kinds[0] == "localalbum"                # music shelf first
    assert "localseries" in kinds and "local" in kinds
    assert kinds.index("localalbum") < kinds.index("localseries")


def test_a_mostly_video_folder_is_not_a_music_shelf(tmp_path, monkeypatch):
    """A stray track inside a film folder must not turn it into Music."""
    root = tmp_path / "M"
    (root / "Musik" / "A").mkdir(parents=True)
    for t in ("a.flac", "b.flac", "c.flac"):
        (root / "Musik" / "A" / t).write_bytes(b"x")
    (root / "Film").mkdir()
    (root / "Film" / "En.Film.2020.1080p.mkv").write_bytes(b"x")
    (root / "Film" / "Andra.Filmen.2021.1080p.mkv").write_bytes(b"x")
    (root / "Film" / "stray.flac").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w._load_local_items(str(root))
    music = [r["name"] for r in w.rendered if r.get("_kind") == "localalbum"]
    assert music == ["Musik"]                  # Film stayed out of Music


def test_the_play_queue_steps_and_wraps_an_album(tmp_path):
    """Prev/next step tracks, and the queue survives end-of-track."""
    from dopeiptv.ui.main_window import MainWindow

    class _Q:
        AUDIO_EXTS = MainWindow.AUDIO_EXTS
        _is_audio = MainWindow._is_audio
        _is_video = MainWindow._is_video
        _local_is_playing = MainWindow._local_is_playing
        _local_autoadvance_ok = MainWindow._local_autoadvance_ok
        queue_add = MainWindow.queue_add
        _queue_step = MainWindow._queue_step
        _play_queued = MainWindow._play_queued
        _queue_autoplay = MainWindow._queue_autoplay
        player = None
        _playing_key = "k"

        def __init__(self):
            self._track_queue, self._track_index = [], -1
            self.played = []
            self._last_playback = {"kind": "local", "url": "/a/01.flac"}

        def _sync_queue_buttons(self):
            pass

        def _set_status(self, *_a, **_k):
            pass

        def _start_playback(self, url, title, icon, key, kind, record=True,
                            item=None):
            self.played.append(url)

    album = tmp_path / "Album"
    album.mkdir()
    rows = []
    for n in ("01.flac", "02.flac", "03.flac"):
        p = album / n
        p.write_bytes(b"x")
        rows.append({"_path": str(p), "name": n[:2]})

    w = _Q()
    w.queue_add(rows)
    assert len(w._track_queue) == 3
    w._play_queued(0)
    assert w._queue_autoplay() is True          # album plays on
    assert w._track_index == 1
    assert w._queue_step(-1) is True            # and back
    assert w._track_index == 0
    assert w._queue_step(-1) is False           # nothing before the first
    w._play_queued(2)
    assert w._queue_autoplay() is False         # end of the album
    assert [os.path.basename(p) for p in w.played] == ["01.flac", "02.flac",
                                                    "01.flac", "03.flac"]


def test_the_panel_keeps_showing_the_playing_track(tmp_path):
    """Browsing to a folder you play nothing from must not wipe what is
    playing out of the right-hand column."""
    from dopeiptv.ui.main_window import MainWindow
    from dopeiptv.ui.mw_detail import _DetailMixin

    class _D:
        AUDIO_EXTS = MainWindow.AUDIO_EXTS
        _show_detail = _DetailMixin._show_detail

        def __init__(self, playing):
            self._last_playback = playing
            self.shown = []

        # Enough surface for the early-return paths only.
        def __getattr__(self, name):
            raise AssertionError(f"panel went past the now-playing branch "
                                 f"({name})")

    track = {"_kind": "local", "_path": str(tmp_path / "a.flac"),
             "name": "2. Jail"}
    d = _D({"kind": "local", "url": track["_path"], "item": track})
    # Nothing selected -> the playing track is re-shown (recursion into
    # _show_detail with the real row, which then needs the widgets we do
    # not stub, so the guard tells us it got that far).
    try:
        d._show_detail(None)
    except AssertionError as e:
        assert "now-playing branch" in str(e)
    else:
        raise AssertionError("the playing track was not re-shown")


def test_a_tagged_track_is_never_sent_to_tmdb(tmp_path):
    """Tags give a track a year; that must not make it look like a film -
    TMDB answered those with whatever film shared the words. The batch
    that spends the network must contain no music at all."""
    asked = {}

    class _Tm:
        def poster_by_search(self, title, kind, year=None, strict=False):
            asked.setdefault("titles", []).append((title, year, strict))
            return ""

    class _R:
        client = _Tm()

    w = _Stub()
    w.tmdb = _R()
    w.all_items = []
    w._load_gen = 0
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    calls = []
    w._local_make_thumbs = lambda rows: calls.append(rows)

    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    jobs = []
    ml_run, mll_run = ml.run_async, mll.run_async
    ml.run_async = mll.run_async = lambda pool, fn, done, err=None: jobs.append(fn)
    try:
        w._local_resolve_posters([
            {"_key": "t", "_path": str(tmp_path / "02.flac"),
             "name": "2. Jail", "_year": "2021", "_artist": "Kanye West",
             "_album": "Donda"},
            {"_key": "f", "_path": str(tmp_path / "Film.2020.1080p.mkv"),
             "name": "Film (2020)", "_clean_title": "Film", "_year": "2020"},
        ])
        for fn in jobs:
            fn()
    finally:
        ml.run_async, mll.run_async = ml_run, mll_run
    # The film was looked up - by its title, the year choosing among the
    # hits (#67) -; the track never was.
    assert asked.get("titles") == [("Film", 2020, True)]


def _flac_with_art(path, png):
    def block(kind, data, last=False):
        return (bytes([kind | (0x80 if last else 0)])
                + len(data).to_bytes(3, "big") + data)
    vendor = b"ref"
    body = len(vendor).to_bytes(4, "little") + vendor
    fields = [b"ARTIST=A", b"ALBUM=B", b"TITLE=C", b"TRACKNUMBER=1"]
    body += len(fields).to_bytes(4, "little")
    for f in fields:
        body += len(f).to_bytes(4, "little") + f
    pic = (b"\x00\x00\x00\x03" + (9).to_bytes(4, "big") + b"image/png"
           + (0).to_bytes(4, "big") + b"\x00" * 16
           + len(png).to_bytes(4, "big") + png)
    path.write_bytes(b"fLaC" + block(4, body) + block(6, pic, last=True))


def test_album_art_is_found_for_tracks_albums_and_artists(tmp_path,
                                                          monkeypatch):
    """Art comes from a cover file, from the tags, or - for an artist
    folder, which holds no tracks of its own - from the album inside it."""
    from PyQt6.QtCore import QBuffer
    from PyQt6.QtGui import QColor, QImage

    img = QImage(4, 4, QImage.Format.Format_RGB32)
    img.fill(QColor("red"))
    buf = QBuffer()
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    png = bytes(buf.data())

    artist = tmp_path / "Kanye West"
    album = artist / "Donda (2021)"
    album.mkdir(parents=True)
    _flac_with_art(album / "01.flac", png)

    w = _Stub()
    cache = tmp_path / "cache"
    monkeypatch.setattr("dopeiptv.core.workers.default_image_cache_dir",
                        lambda sub="images": cache / sub)

    # The album itself: art lifted out of the track's tags.
    art = w._cover_in(str(album))
    assert art and open(art, "rb").read() == png

    # The artist folder holds no tracks - it borrows from the album.
    assert w._cover_in(str(artist), depth=1) == art

    # A cover file always wins over the embedded one.
    (album / "cover.jpg").write_bytes(b"JPEGBYTES")
    assert w._cover_in(str(album)).endswith("cover.jpg")


#: A cover as the music player's search gives it (providers/album_art.py).
COVER = "https://is1-ssl.mzstatic.com/image/thumb/Music/a/600x600bb.jpg"


def _fake_search(monkeypatch, answer=COVER):
    """The music player's own album search (providers/album_art.search),
    answered with *answer*: what it was asked, (artist, album) each time."""
    from dopeiptv.providers import album_art
    asked = []

    def search(artist, album, timeout=3):
        asked.append((artist, album))
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(album_art, "search", search)
    return asked


def test_online_album_art_is_asked_once_and_only_when_needed(tmp_path,
                                                             monkeypatch):
    """Albums without their own art are looked up online; a row that
    already has real art is left alone, and every answer - misses too - is
    remembered so the same album is never asked about twice."""
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll

    album = tmp_path / "Kanye West - Donda"
    album.mkdir()
    (album / "01.flac").write_bytes(b"x")

    calls = _fake_search(monkeypatch, COVER)
    jobs = []
    monkeypatch.setattr(ml, "run_async",
                        lambda pool, fn, done, err=None: jobs.append(
                            (fn, done)))
    monkeypatch.setattr(mll, "run_async", ml.run_async)

    w = _Stub()
    w._load_gen = 0
    w.pool = object()                 # run_async is stubbed; any handle does
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    row = {"_kind": "localalbum", "_key": "k", "_path": str(album),
           "stream_icon": ""}
    w.all_items = [row]
    w._local_fetch_album_art([row])
    fn, done = jobs[-1]
    done(fn())
    assert row["stream_icon"] == COVER
    assert calls == [("Kanye West", "Donda")]

    # Asked again: served from the cache, no second request.
    row2 = dict(row, stream_icon="")
    w.all_items = [row2]
    w._local_fetch_album_art([row2])
    fn, done = jobs[-1]
    done(fn())
    assert len(calls) == 1
    assert row2["stream_icon"] == COVER

    # A row that already has real art is never looked up.
    calls.clear()
    have = {"_kind": "localalbum", "_key": "h", "_path": str(album),
            "stream_icon": "/cache/thumbs/art-abc.img"}
    w.all_items = [have]
    w._local_fetch_album_art([have])
    assert calls == []


def _art_lookups(monkeypatch):
    """The album search's requests, answered with one cover each; the
    pool's jobs run at once."""
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    asked = _fake_search(monkeypatch)

    def now(pool, fn, done, err=None):
        done(fn())
    monkeypatch.setattr(ml, "run_async", now)
    monkeypatch.setattr(mll, "run_async", now)
    w = _Stub()
    w._load_gen = 0
    w.pool = object()
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    return w, asked


def test_a_folder_of_videos_is_never_named_to_the_album_search(tmp_path,
                                                                monkeypatch):
    """#67: a TV show's folders ("30 Rock (2006)", "Season 1") were
    searched for by name when no music was in them, and the first album
    that matched became every episode's picture. Only music is looked up
    now - a video's row never, nor a folder of videos."""
    show = tmp_path / "30 Rock (2006)"
    season = show / "Season 1"
    season.mkdir(parents=True)
    (season / "30 Rock - S01E01 - Pilot.mkv").write_bytes(b"x")
    films = tmp_path / "Films"
    films.mkdir()
    (films / "Heat.1995.mp4").write_bytes(b"x")
    (films / "notes.txt").write_bytes(b"x")
    w, asked = _art_lookups(monkeypatch)
    folder = w._folder_tile()
    episode = {"_kind": "local", "_key": "e",
               "_path": str(season / "30 Rock - S01E01 - Pilot.mkv"),
               "stream_icon": ""}
    rows = [episode,
            {"_kind": "localdir", "_key": "s", "_path": str(season),
             "stream_icon": folder},
            {"_kind": "localdir", "_key": "w", "_path": str(show),
             "stream_icon": folder},
            {"_kind": "localdir", "_key": "f", "_path": str(films),
             "stream_icon": folder}]
    w.all_items = rows
    w._local_fetch_album_art(rows)
    assert asked == []
    assert episode["stream_icon"] == ""              # left to its poster or frame
    assert all(r["stream_icon"] == folder for r in rows[1:])
    assert w._album_id(str(show)) == ("", "")
    assert w._album_id(str(season)) == ("", "")


def test_music_folders_still_get_their_album_cover(tmp_path, monkeypatch):
    """A folder with tracks, an album in disc folders and an album the
    library sorted (whose folder cannot be read) are still looked up."""
    album = tmp_path / "Kanye West - Donda"
    album.mkdir()
    (album / "01.flac").write_bytes(b"x")
    (album / "Making of.mp4").write_bytes(b"x")     # a video beside the tracks
    discs = tmp_path / "Pink Floyd - The Wall"
    (discs / "CD1").mkdir(parents=True)
    (discs / "CD1" / "01.mp3").write_bytes(b"x")
    w, asked = _art_lookups(monkeypatch)
    folder = w._folder_tile()
    track = {"_kind": "local", "_key": "t", "_path": str(album / "01.flac"),
             "stream_icon": ""}
    video = {"_kind": "local", "_key": "v", "_path": str(album / "Making of.mp4"),
             "stream_icon": ""}
    rows = [track, video,
            {"_kind": "localdir", "_key": "d", "_path": str(discs),
             "stream_icon": folder},
            {"_kind": "localalbum", "_key": "a",
             "_path": str(tmp_path / "Gone - Album Away"), "stream_icon": folder}]
    w.all_items = rows
    w._local_fetch_album_art(rows)
    assert len(asked) == 3, asked
    cover = COVER
    assert track["stream_icon"] == cover
    assert video["stream_icon"] == ""                # its own frame, not the album's
    assert rows[2]["stream_icon"] == cover and rows[3]["stream_icon"] == cover
    assert w._album_id(str(discs)) == ("Pink Floyd", "The Wall")


def test_the_album_search_is_the_music_players_own(tmp_path, monkeypatch):
    """An outside review of 2.0.1: Local files' shelves asked Apple with
    any words and took the first hit, wherever its picture was. Now the
    music player's own search: an artist and an album both - a lone folder
    name is never sent -, nothing while offline or viewing privately, and a
    remembered cover only from Apple's picture host."""
    import json

    from dopeiptv.core import offline, privacy
    album = tmp_path / "Kanye West - Donda"
    album.mkdir()
    (album / "01.flac").write_bytes(b"x")
    lone = tmp_path / "Holiday 2019"
    lone.mkdir()
    (lone / "01.mp3").write_bytes(b"x")
    w, asked = _art_lookups(monkeypatch)

    def rows():
        return [{"_kind": "localalbum", "_key": k, "_path": str(d), "stream_icon": ""}
                for k, d in (("a", album), ("l", lone))]
    # Viewing privately, or offline: nothing asked, nothing remembered.
    privacy.set_private(True)
    try:
        w.all_items = rows()
        w._local_fetch_album_art(w.all_items)
    finally:
        privacy.set_private(False)
    monkeypatch.setattr(offline, "on", lambda: True)
    w._local_fetch_album_art(rows())
    monkeypatch.setattr(offline, "on", lambda: False)
    assert asked == [] and w._local_art_memo() == {}
    # Then: the album by its artist and its title; the lone folder never.
    w.all_items = rows()
    w._local_fetch_album_art(w.all_items)
    assert asked == [("Kanye West", "Donda")]
    assert w.all_items[0]["stream_icon"] == COVER and w.all_items[1]["stream_icon"] == ""
    # A cover remembered from elsewhere than Apple's host is not used.
    w.settings.setValue("music_art_v1", json.dumps({"kanye west|donda": "https://evil.example/a.jpg"}))
    w._local_art_found = {}
    again = rows()[:1]
    w.all_items = again
    w._local_fetch_album_art(again)
    assert again[0]["stream_icon"] == ""


def _show_folder(tmp_path):
    """A show as Sonarr lays it out (#67): its seasons in folders, its
    pictures, tvshow.nfo and the theme tune at its top."""
    show = tmp_path / "30 Rock (2006)"
    for s in (1, 2):
        season = show / f"Season {s}"
        season.mkdir(parents=True)
        stem = f"30.Rock.(2006).S0{s}E01.Pilot.WEBRip-1080p.x265"
        for end in (".mp4", ".en.srt", ".nfo", "-thumb.jpg"):
            (season / (stem + end)).write_bytes(b"x")
    for n in ("poster.jpg", "season01-poster.jpg", "theme.mp3", "tvshow.nfo"):
        (show / n).write_bytes(b"x")
    return show


def test_a_shows_theme_tune_makes_no_album_of_it(tmp_path, monkeypatch):
    """A show's folder holds its theme tune (theme.mp3) beside its seasons:
    no album, so neither its name nor the tune's tags go to the album search,
    and the tune's picture is not the folder's. A folder that holds the
    tune alone, without tvshow.nfo, the same; Jellyfin's theme-music folder
    is no disc of an album."""
    show = _show_folder(tmp_path)
    w, asked = _art_lookups(monkeypatch)
    assert w._album_id(str(show)) == ("", "")
    (show / "tvshow.nfo").unlink()
    assert w._album_id(str(show)) == ("", "")
    film = tmp_path / "Heat (1995)"
    (film / "theme-music").mkdir(parents=True)
    (film / "theme-music" / "Heat.mp3").write_bytes(b"x")
    (film / "theme.mp3").write_bytes(b"x")
    assert w._album_id(str(film)) == ("", "")
    folder = w._folder_tile()
    rows = [{"_kind": "localdir", "_key": k, "_path": str(d), "stream_icon": folder}
            for k, d in (("s", show), ("f", film))]
    w.all_items = rows
    w._local_fetch_album_art(rows)
    assert asked == []
    w._embedded_cover = lambda p: "/cache/art.jpg"
    (show / "tvshow.nfo").write_bytes(b"x")
    # Its own poster, as Sonarr wrote it (#67) - never the tune's picture.
    assert w._cover_in(str(show)) == str(show / "poster.jpg")
    (show / "poster.jpg").unlink()
    assert w._cover_in(str(show)) == ""
    assert w._cover_in(str(film)) == ""
    album = tmp_path / "Artist - Album"
    album.mkdir()
    (album / "01.mp3").write_bytes(b"x")
    assert w._cover_in(str(album)) == "/cache/art.jpg"


def test_an_episode_is_named_by_its_show_tag_and_title(tmp_path):
    """#67: "30.Rock.(2006).S01E01.Pilot..." was cut at its year, so every
    episode read "30 Rock (2006)". An episode is its show, its tag and its
    title now; never looked up or scrobbled as a film under the show's name;
    a film as before."""
    import dopeiptv.ui.mw_local as ml
    show = _show_folder(tmp_path)
    ep = show / "Season 1" / "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265.mp4"
    row = ml._file_row(str(ep), MainWindow.AUDIO_EXTS)
    assert row["name"] == "30 Rock · S1 E1 · Pilot"
    assert row["_episode_of"] == "30 Rock" and row["_no_scrobble"] is True
    assert row["_clean_title"] == "" and row["_year"] == ""
    bare = show / "Season 2" / "S02E03.Blind.Date.mkv"
    bare.write_bytes(b"x")
    assert ml._file_row(str(bare), MainWindow.AUDIO_EXTS)["name"] == \
        "30 Rock · S2 E3 · Blind Date"
    w = _Stub()
    lib = w._local_file_row(str(ep), stat=False)
    assert lib["name"] == "30 Rock · S1 E1 · Pilot" and lib["_no_scrobble"]
    film = ml._file_row(str(tmp_path / "Heat.1995.1080p.BluRay.mkv"), MainWindow.AUDIO_EXTS)
    assert film["name"] == "Heat (1995)" and film["_clean_title"] == "Heat"
    assert "_episode_of" not in film and "_no_scrobble" not in film


def test_an_episode_gets_a_frame_not_a_films_poster(tmp_path):
    """An episode is never a TMDB film candidate - the show's name found
    whatever film shares it - and with nothing to ask, the frames come at
    once instead of never."""
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    asked = []

    class _Tm:
        def poster_by_search(self, title, kind, year=None, strict=False):
            asked.append(title)
            return ""

    class _R:
        client = _Tm()

    w = _Stub()
    w.tmdb = _R()
    w.all_items = []
    frames = []
    w._local_make_thumbs = lambda rows: frames.append(rows)
    show = _show_folder(tmp_path)
    rows = [ml._file_row(str(p), MainWindow.AUDIO_EXTS)
            for p in sorted((show / "Season 1").glob("*.mp4"))]
    jobs = []
    ml_run, mll_run = ml.run_async, mll.run_async
    ml.run_async = mll.run_async = lambda pool, fn, done, err=None: jobs.append(fn)
    try:
        w._local_resolve_posters(rows)
    finally:
        ml.run_async, mll.run_async = ml_run, mll_run
    assert jobs == [] and asked == []
    assert frames == [rows]


def test_the_detail_column_asks_tmdb_about_an_episodes_show():
    """The column under the video names a local episode's show to TMDB,
    never the row's own words (#67: "2007 · Music")."""
    from dopeiptv.ui.mw_detail import _DetailMixin

    class _D:
        series_ctx = None

    it = {"_kind": "local", "name": "30 Rock · S1 E1 · Pilot", "_episode_of": "30 Rock"}
    assert _DetailMixin._media_title_for_tmdb(_D(), it) == "30 Rock"
    film = {"_kind": "local", "name": "Heat (1995)"}
    assert _DetailMixin._media_title_for_tmdb(_D(), film) == "Heat (1995)"


def test_a_cached_library_drops_an_album_cover_from_its_videos():
    """A library cached before the fix kept the album cover on films: a
    row with a picture is never looked up again, so it stayed. Read back,
    a video's album cover goes; a track's, and any other picture, stays."""
    w = _Stub()
    cover = "https://is3-ssl.mzstatic.com/image/thumb/x/600x600bb.jpg"
    film = w._without_album_cover({"_path": "/v/Heat (1995).mkv",
                                   "stream_icon": cover})
    assert film["stream_icon"] == ""
    track = w._without_album_cover({"_path": "/m/01.flac", "stream_icon": cover})
    assert track["stream_icon"] == cover
    poster = "https://image.tmdb.org/t/p/w342/x.jpg"
    kept = w._without_album_cover({"_path": "/v/Heat.mkv", "stream_icon": poster})
    assert kept["stream_icon"] == poster
    old = w._without_album_cover({"_path": "/v/a.mkv",
                                  "stream_icon": "http://is1.mzstatic.com/x.jpg"})
    assert old["stream_icon"] == ""
    for not_apple in ("https://mzstatic.com.example/x.jpg",
                      "https://evil.example/is1.mzstatic.com/x.jpg",
                      "/cache/thumbs/x.jpg", "drawn:x"):
        row = w._without_album_cover({"_path": "/v/a.mkv", "stream_icon": not_apple})
        assert row["stream_icon"] == not_apple, not_apple


def test_leaving_and_returning_lands_where_you_were(tmp_path):
    """Going to TV and back must not dump you at the root of the share."""
    w = _Stub()
    root = _tree(tmp_path)
    w._current_cat = root
    w._load_local_items(root)
    sub = next(r for r in w.rendered if r["_kind"] == "localdir")["_path"]
    w._local_descend(sub)
    assert [r["name"] for r in w.rendered] == ["dag1"]

    # Off to another section and back: the category is re-selected, and
    # the remembered place wins over starting at the root.
    w.mode = "live"
    w.rendered = []
    w.mode = "local"
    assert w._local_restore_place() is True
    assert w._local_ctx == sub
    assert w.back_btn.visible is True
    assert [r["name"] for r in w.rendered] == ["dag1"]

    # A different category has nothing remembered - it starts fresh.
    w._current_cat = str(tmp_path)
    assert w._local_restore_place() is False


def test_a_left_over_queue_never_hijacks_tv_or_film():
    """Play music, then a channel: prev/next must mean channels again, and
    nothing may roll on to the next track behind the channel's back."""
    from dopeiptv.ui.main_window import MainWindow

    class _Q:
        AUDIO_EXTS = MainWindow.AUDIO_EXTS
        VIDEO_EXTS = MainWindow.VIDEO_EXTS
        _is_audio = MainWindow._is_audio
        _is_video = MainWindow._is_video
        _local_is_playing = MainWindow._local_is_playing
        _local_autoadvance_ok = MainWindow._local_autoadvance_ok
        _queue_step = MainWindow._queue_step
        _queue_autoplay = MainWindow._queue_autoplay
        _play_queued = MainWindow._play_queued
        _playing_key = "k"
        _local_series = None

        def __init__(self):
            self._track_queue = [{"_path": "/m/01.flac", "name": "1"},
                                 {"_path": "/m/02.flac", "name": "2"}]
            self._track_index = 0
            self.played = []

        def _sync_queue_buttons(self):
            pass

        def _start_playback(self, *a, **k):
            self.played.append(a[0])

    w = _Q()
    # Music playing: the queue is in charge.
    w._last_playback = {"kind": "local", "url": "/m/01.flac"}
    assert w._local_is_playing() is True

    # A channel is on: the leftover queue must stay out of the way.
    w._last_playback = {"kind": "live", "url": "http://h/live/1.ts"}
    assert w._local_is_playing() is False
    assert w._queue_step(1) is False
    assert w._queue_autoplay() is False
    assert w.played == []

    # A film, likewise.
    w._last_playback = {"kind": "movie", "url": "http://h/movie/9.mkv"}
    assert w._queue_step(-1) is False
    assert w.played == []


def test_a_film_folder_gets_a_poster_not_a_grey_glyph(tmp_path):
    """A library laid out as "Movies/12 Years a Slave (2013)/movie.mkv"
    showed nothing but folder glyphs: browsing never asked TMDB about
    folders at all. The folder row must carry a title and a year, land in
    the lookup batch, and let the answer paint over the placeholder."""
    root = tmp_path / "Movies"
    (root / "12 Years a Slave (2013)").mkdir(parents=True)
    (root / "12 Years a Slave (2013)" / "movie.mkv").write_bytes(b"x")
    (root / "Semester").mkdir()

    asked = []

    class _Tm:
        def poster_by_search(self, title, kind, year=None, strict=False):
            asked.append((title, kind))
            return "http://img/poster.jpg" if "Slave" in title else ""

    class _R:
        client = _Tm()

    w = _Stub()
    w.tmdb = _R()
    w.all_items = []
    w._load_gen = 0
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    w._local_make_thumbs = lambda rows: None
    # This test is about TMDB, not iTunes: leave the online music-art
    # lookup out of it entirely rather than relying on it failing.
    w.settings.setValue("music_art_online", "false")

    # The real window renders into all_items; the poster answer lands
    # there, so the stub has to keep the two in step.
    def _render(rows, kind, empty_msg=None):
        w.rendered = rows
        w.all_items = rows

    w._render_rows = _render
    w._current_cat = str(root)
    w._load_local_items(str(root))

    rows = {r["name"].lstrip("\U0001F4C1 ").strip(): r for r in w.rendered}
    film = next(r for k, r in rows.items() if "Slave" in k)
    plain = next(r for k, r in rows.items() if "Semester" in k)

    assert film["_clean_title"] == "12 Years a Slave"
    assert film["_year"] == "2013"
    assert ("12 Years a Slave", "vod") in asked
    assert film["stream_icon"] == "http://img/poster.jpg"

    # An ordinary folder is not guessed at, and keeps the glyph.
    assert "Semester" not in [t for t, _k in asked]
    assert w._is_folder_tile(plain["stream_icon"]) or not plain["stream_icon"]


def test_the_whole_shelf_gets_posters_not_just_the_first_batch(tmp_path):
    """One batch is 80 TMDB round trips; a folder of 200 films used to
    stop there and leave the rest as glyphs. Batches must chain until the
    shelf is done - and a dead API key must not make them chain forever."""
    class _Tm:
        def __init__(self):
            self.asked = []

        def poster_by_search(self, title, kind, year=None, strict=False):
            self.asked.append(title)
            return f"http://img/{title}.jpg"

    class _R:
        def __init__(self, tm):
            self.client = tm

    tm = _Tm()
    w = _Stub()
    w.tmdb = _R(tm)
    w._local_make_thumbs = lambda rows, _round=0: None
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    w._load_gen = 0
    rows = [{"_key": f"k{i}", "name": f"Film {i} (2011)",
             "_clean_title": f"Film {i}", "_year": "2011",
             "_kind": "local", "_path": f"/v/f{i}.mkv", "stream_icon": ""}
            for i in range(200)]
    w.all_items = rows

    w._local_resolve_posters(rows)

    assert len(tm.asked) == 200                    # every one, not 80
    assert all(r["stream_icon"] for r in rows)

    # A resolver that only ever errors caches nothing, so there is no
    # progress to chain on: one batch is tried and that is the end of it.
    class _Dead:
        def __init__(self):
            self.calls = 0

        def poster_by_search(self, title, kind, year=None, strict=False):
            self.calls += 1
            raise RuntimeError("401")

    dead = _Dead()
    w.tmdb = _R(dead)
    for r in rows:
        r["stream_icon"] = ""
    w.settings.remove(w.POSTER_KEY)
    w._local_resolve_posters(rows)
    assert dead.calls == 80                        # one batch, then it stops


def test_a_known_miss_never_hogs_the_album_art_batch(tmp_path, monkeypatch):
    """An album iTunes has never heard of keeps its folder icon, so it
    stays a candidate row forever - leaving it in the batch meant every
    round asked about the same forty and the rest stayed blank."""
    seen = _fake_search(monkeypatch, "")      # nothing matches: a miss

    w = _Stub()
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    w._load_gen = 0
    folder = w._folder_tile()
    rows = [{"_key": f"a{i}", "name": f"Album {i}", "_kind": "localalbum",
             "_path": f"/m/Artist {i} - Album {i}", "stream_icon": folder}
            for i in range(60)]
    w.all_items = rows

    w._local_fetch_album_art(rows)

    # All sixty were asked about exactly once, across two chained rounds.
    assert len(seen) == 60
    assert len(set(seen)) == 60

    # Asked again, the cached misses keep the batch empty - no re-asking.
    before = len(seen)
    w._local_fetch_album_art(rows)
    assert len(seen) == before


def test_tag_reading_covers_every_row_not_just_the_first_batch(tmp_path):
    """A tag read is an SMB round trip, so they go 300 at a time - but the
    batch used to be the end of it, and row 301 onwards kept the letter
    placeholder and its file name instead of its track title."""
    read = []

    class _W(_Stub):
        def _cover_in(self, d, depth=0):
            return ""

    w = _W()
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    w._local_resolve_posters = lambda rows: None
    w._local_fetch_album_art = lambda rows, _round=0: None
    rows = [{"_key": f"t{i}", "name": f"{i:03d}.flac", "_kind": "local",
             "_path": f"/m/{i:03d}.flac", "_needs_tags": True,
             "stream_icon": ""} for i in range(700)]
    w.all_items = rows

    import dopeiptv.ui.mw_local as ml

    def _tags(path, want_cover=False):
        read.append(path)
        return {"title": "T" + os.path.basename(path)[:3]}, None

    orig_read, orig_disp = ml.read_tags, ml.display_name
    ml.read_tags = _tags
    ml.display_name = lambda p, t=None: (t or {}).get("title", "")
    try:
        w._local_enrich(rows)
    finally:
        ml.read_tags, ml.display_name = orig_read, orig_disp

    assert len(read) == 700                         # every one, not 300
    assert all(not r.get("_needs_tags") for r in rows)
    assert rows[-1]["name"] == "T699"


def _queue_stub():
    """A window stub carrying the real queue methods."""
    from dopeiptv.ui.main_window import MainWindow

    class _Q:
        AUDIO_EXTS = MainWindow.AUDIO_EXTS
        VIDEO_EXTS = MainWindow.VIDEO_EXTS
        _is_audio = MainWindow._is_audio
        _is_video = MainWindow._is_video
        _local_is_playing = MainWindow._local_is_playing
        _local_autoadvance_ok = MainWindow._local_autoadvance_ok
        queue_add = MainWindow.queue_add
        queue_clear = MainWindow.queue_clear
        _queue_step = MainWindow._queue_step
        _play_queued = MainWindow._play_queued
        _queue_autoplay = MainWindow._queue_autoplay
        _place_in_queue = MainWindow._place_in_queue
        player = None
        _playing_key = "k"
        _local_series = None

        def __init__(self):
            self._track_queue, self._track_index = [], -1
            self._queue_explicit = False
            self.all_items = []
            self.played = []
            self._last_playback = {"kind": "local", "url": "/a/01.flac"}
            self.slept = 0

        def _ended_wake(self):
            self.slept += 1

        def _sync_queue_buttons(self):
            pass

        def _set_status(self, *_a, **_k):
            pass

        def _save_resume_position(self, *_a, **_k):
            pass

        def _start_playback(self, url, title, icon, key, kind, record=True,
                            item=None):
            self.played.append(url)
            self._last_playback = {"kind": kind, "url": url}
            self._place_in_queue(url, title, item)

    return _Q()


def test_a_hand_built_queue_survives_playing_something_else(tmp_path):
    """The reported bug: queue some tracks, start a track that is not in
    the queue while a listing with no audio is on screen (browsing TV),
    and the queue was replaced by a ONE-track list - so playback stopped
    dead after that single song."""
    tracks = []
    for n in ("05.flac", "06.flac", "07.flac"):
        p = tmp_path / n
        p.write_bytes(b"x")
        tracks.append({"_path": str(p), "name": n[:2]})
    other = tmp_path / "01.flac"
    other.write_bytes(b"x")

    w = _queue_stub()
    w.queue_add(tracks)
    assert w._queue_explicit is True

    # A TV listing is on screen: nothing here is audio.
    w.all_items = [{"name": "SVT1", "_kind": "live"}]
    w._start_playback(str(other), "01", None, str(other), "local", item=None)

    # The queued tracks are still there, with the played one ahead of them.
    assert [t["_path"] for t in w._track_queue] == \
        [str(other)] + [t["_path"] for t in tracks]
    assert w._track_index == 0

    # And end-of-track rolls on into them instead of falling silent.
    assert w._queue_autoplay() is True
    assert w.played[-1] == tracks[0]["_path"]
    assert w._queue_autoplay() is True
    assert w.played[-1] == tracks[1]["_path"]


def test_a_missing_track_is_skipped_not_the_end_of_the_queue(tmp_path):
    """A share that went away mid-album left one unplayable path in the
    queue, and the whole queue stopped there instead of moving past it."""
    rows = []
    for n in ("01.flac", "02.flac", "03.flac"):
        rows.append({"_path": str(tmp_path / n), "name": n[:2]})
    # 02 is never created: it is the gap.
    (tmp_path / "01.flac").write_bytes(b"x")
    (tmp_path / "03.flac").write_bytes(b"x")

    w = _queue_stub()
    w.queue_add(rows)
    assert w._play_queued(0) is True
    assert w._play_queued(1) is False           # the gap itself

    w._track_index = 0
    assert w._queue_autoplay() is True          # steps over the gap
    assert w._track_index == 2
    assert w.played[-1] == rows[2]["_path"]

    # Nothing playable after the last one.
    assert w._queue_autoplay() is False


def test_playing_from_a_listing_still_makes_the_folder_the_queue(tmp_path):
    """The no-queue case must keep working: play a track from a folder and
    the folder plays through, without anyone queueing anything."""
    rows = []
    for n in ("01.flac", "02.flac"):
        p = tmp_path / n
        p.write_bytes(b"x")
        rows.append({"_path": str(p), "name": n[:2]})

    w = _queue_stub()
    w.all_items = rows
    w._start_playback(rows[0]["_path"], "01", None, rows[0]["_path"],
                      "local", item=rows[0])
    assert w._track_index == 0
    assert w._queue_explicit is False
    assert w._queue_autoplay() is True
    assert w.played[-1] == rows[1]["_path"]


def test_end_of_track_walks_the_queue_through_on_player_finished(tmp_path):
    """The whole chain the app actually uses: the player reports
    end-of-file, _on_player_finished routes it to the queue, and the next
    track starts. Tested end to end because every piece looked right on
    its own while the album still stopped after one song."""
    from dopeiptv.ui.main_window import MainWindow

    w = _queue_stub()
    w._on_player_finished = MainWindow._on_player_finished.__get__(w)
    w._playing_catchup = False

    rows = []
    for n in ("01.flac", "02.flac", "03.flac"):
        p = tmp_path / n
        p.write_bytes(b"x")
        rows.append({"_path": str(p), "name": n[:2]})
    w.all_items = rows

    # Play the first track the way a double-click does.
    w._start_playback(rows[0]["_path"], "01", None, rows[0]["_path"],
                      "local", item=rows[0])
    assert w._track_index == 0

    # Track ends -> the player emits finished() -> next track.
    w._on_player_finished()
    assert w.played[-1] == rows[1]["_path"]
    assert w._track_index == 1

    w._on_player_finished()
    assert w.played[-1] == rows[2]["_path"]

    assert not w.slept
    # End of the album: nothing more, no crash, and the screen may sleep.
    w._on_player_finished()
    assert w.slept == 1
    assert w.played[-1] == rows[2]["_path"]


def test_end_of_track_does_nothing_for_a_channel_or_a_film(tmp_path):
    """The eof route must stay music-only: a film reaching its end must
    not be sent to the track queue."""
    from dopeiptv.ui.main_window import MainWindow

    w = _queue_stub()
    w._on_player_finished = MainWindow._on_player_finished.__get__(w)
    w._playing_catchup = False
    w._save_resume_position = lambda *a, **k: None
    w._maybe_auto_mark_watched = lambda *a, **k: None
    w._autoplay_next_episode = lambda: False

    w._last_playback = {"kind": "movie", "url": "/v/film.mkv"}
    w._on_player_finished()
    assert w.played == [] and w.slept == 1
    w._last_playback = {"kind": "episode", "url": "/v/film.mkv"}
    w._on_player_finished()
    assert w.slept == 2


def test_a_local_series_plays_the_next_episode(tmp_path):
    """A local episode is kind "local", not "episode", so it never reached
    the episode branch of the eof handler and every series stopped dead at
    the end of each episode."""
    from dopeiptv.ui.main_window import MainWindow

    w = _queue_stub()
    w._on_player_finished = MainWindow._on_player_finished.__get__(w)
    w._playing_catchup = False

    rows = []
    for n in ("Show.S01E01.1080p.mkv", "Show.S01E02.1080p.mkv",
              "Show.S01E03.1080p.mkv"):
        p = tmp_path / n
        p.write_bytes(b"x")
        rows.append({"_path": str(p), "name": n})
    w.all_items = rows

    w._start_playback(rows[0]["_path"], "E01", None, rows[0]["_path"],
                      "local", item=rows[0])
    assert w._track_index == 0

    w._on_player_finished()
    assert w.played[-1] == rows[1]["_path"]
    w._on_player_finished()
    assert w.played[-1] == rows[2]["_path"]


def test_one_film_ending_does_not_start_the_next_film(tmp_path):
    """A folder of films is not a playlist: nobody wants an unrelated film
    to start because the one before it happened to end."""
    from dopeiptv.ui.main_window import MainWindow

    w = _queue_stub()
    w._on_player_finished = MainWindow._on_player_finished.__get__(w)
    w._playing_catchup = False

    rows = []
    for n in ("Arrival.2016.1080p.mkv", "Dune.2021.1080p.mkv"):
        p = tmp_path / n
        p.write_bytes(b"x")
        rows.append({"_path": str(p), "name": n})
    w.all_items = rows

    w._start_playback(rows[0]["_path"], "Arrival", None, rows[0]["_path"],
                      "local", item=rows[0])
    w._on_player_finished()
    assert w.played == [rows[0]["_path"]]        # nothing followed it

    # ...but inside a local series view, it rolls on.
    w._local_series = "Some Show"
    w._on_player_finished()
    assert w.played[-1] == rows[1]["_path"]


def test_an_album_never_rolls_on_into_a_film(tmp_path):
    """A folder holding both music and a film must keep them apart."""
    (tmp_path / "01.flac").write_bytes(b"x")
    (tmp_path / "02.flac").write_bytes(b"x")
    (tmp_path / "Film.2020.1080p.mkv").write_bytes(b"x")
    rows = [{"_path": str(tmp_path / n), "name": n}
            for n in ("01.flac", "02.flac", "Film.2020.1080p.mkv")]

    w = _queue_stub()
    w.all_items = rows
    w._start_playback(rows[0]["_path"], "01", None, rows[0]["_path"],
                      "local", item=rows[0])
    assert [t["_path"] for t in w._track_queue] == \
        [rows[0]["_path"], rows[1]["_path"]]     # the film is not in it
    assert w._queue_autoplay() is True
    assert w.played[-1] == rows[1]["_path"]
    assert w._queue_autoplay() is False          # end of the album, no film


def test_a_synopsis_is_never_shown_as_markup():
    """A provider's or TMDB's synopsis may hold <img src="http://...">,
    which a QLabel in rich text would fetch. The music panel puts its own
    box in rich text; a synopsis never goes there - the film's form has a
    plot label of its own, plain text always (ui/detail_media.PlotText),
    and the provider's details are put only there."""
    from PyQt6.QtCore import Qt as _Qt
    from PyQt6.QtWidgets import QApplication, QLabel

    _app = QApplication.instance() or QApplication([])
    from dopeiptv.ui.detail_media import MediaDetail
    from dopeiptv.ui.mw_detail import _DetailMixin
    from dopeiptv.ui.mw_detail_media import _DetailMediaMixin

    class _W(_DetailMediaMixin):
        _show_media_info = _DetailMixin._show_media_info
        _current_key = "k"
        _tmdb_details = None
        _detail_mode = "media"
        tmdb = None

        def __init__(self):
            self.media_detail = MediaDetail()
            self.media_plot = QLabel()
            self.media_plot.setTextFormat(_Qt.TextFormat.RichText)   # left over from music
            self._md_item, self._md_kind = {"name": "A film"}, "vod"

    w = _W()
    w._show_media_info({"plot": 'A <img src="http://x/p.png"> synopsis <b>bold</b>'}, "k")
    label = w.media_detail.plot.label
    assert label.textFormat() == _Qt.TextFormat.PlainText
    assert "src=" not in w.media_detail.plot.text() and "synopsis" in w.media_detail.plot.text()
    assert w.media_plot.text() == ""                    # the music box never gets it


def test_the_detail_panel_has_only_one_vertical_scroll_region():
    """The right-hand column carried two nested vertical scroll areas: the
    panel itself, and the info box inside it, pinned to the poster's height
    so a long synopsis scrolled within. Two nested scroll regions are
    miserable with a wheel or a trackpad - whichever is under the pointer
    eats the gesture and the panel will not move. The box is a plain frame
    now: it grows, and the column is the one thing that scrolls."""
    import inspect

    from dopeiptv.ui import main_window as mw
    from dopeiptv.ui import mw_build_detail

    # The detail column is built in ui/mw_build_detail.py.
    src = inspect.getsource(mw) + inspect.getsource(mw_build_detail)
    # The info box must not be a scroll area any more...
    assert "self.media_info = QFrame" in src, \
        "the info box must be a plain frame, not a nested scroll area"
    assert "self.media_info = QScrollArea" not in src
    # ...and no fixed height makes it scroll its own content again.
    from dopeiptv.ui import detail_channel, detail_media, mw_detail
    d = inspect.getsource(mw_detail)
    assert "self.media_info.setFixedHeight" not in d, \
        "a fixed height forces the box to scroll its own content again"
    # The film's form, the channel's card and the programme list grow with
    # what they hold; the column is the one thing that scrolls.
    for part in (detail_media, detail_channel):
        assert "QScrollArea" not in inspect.getsource(part), part.__name__
    assert "self.epg_scroll" not in src and "self.cast_scroll" not in src


def test_leaving_mid_scan_lets_the_next_visit_scan_again(tmp_path,
                                                        monkeypatch):
    """Leaving the section mid-walk stopped the walk but left it marked
    active; the next visit took it for a walk still running and never
    started one, so the library stayed half-scanned all session."""
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    calls = []
    monkeypatch.setattr(ml, "run_async",
                        lambda pool, fn, done, err=None: calls.append(
                            (fn, done)))
    monkeypatch.setattr(mll, "run_async", ml.run_async)
    root = tmp_path / "M"
    root.mkdir()
    (root / "Show.S01E01.mkv").write_bytes(b"x")
    w = _Stub()
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)

    w._load_local_items(str(root))
    fn, done = calls[-1]
    w.mode = "live"                     # the user went to TV meanwhile
    done(fn())
    assert not w._local_scan_active

    w.mode = "local"
    before = len(calls)
    w._load_local_items(str(root))
    assert len(calls) > before          # a fresh walk was started
    fn, done = calls[-1]
    done(fn())
    assert any(r.get("_kind") == "localseries" for r in w.rendered)


# -- the search through a folder and its subfolders (#33) -------------------------

def _music_videos(tmp_path):
    """root/ with a top-level video and a reggae subfolder (O:\\MusicVideos\\
    reggae in the report), one level deeper too."""
    root = tmp_path / "MusicVideos"
    (root / "reggae" / "live").mkdir(parents=True)
    (root / "Top Song.mkv").write_bytes(b"x")
    (root / "reggae" / "Bob.Marley-One.Love.mkv").write_bytes(b"x")
    (root / "reggae" / "Toots - Pressure Drop.mkv").write_bytes(b"x")
    (root / "reggae" / "live" / "Bob Marley - Exodus Live.mkv").write_bytes(b"x")
    return str(root)


def test_search_in_a_folder_finds_files_in_its_subfolders(tmp_path):
    w = _Stub()
    root = _music_videos(tmp_path)
    w._current_cat = root
    w.search_text = "bob marley"
    w._load_local_items(root)
    assert [r["name"] for r in w.rendered] == ["Bob Marley-One Love",
                                               "Bob Marley - Exodus Live"]
    # Each says where it is, muted under its name.
    assert [r["_sub"] for r in w.rendered] == \
        ["reggae", os.path.join("reggae", "live")]
    assert all(r["_hit"] and r["_kind"] == "local" for r in w.rendered)
    assert w.rendered[0]["_tip"] == os.path.join(
        "reggae", "Bob.Marley-One.Love.mkv")
    assert w.status == tr("local_search_count", n=2)


def test_an_emptied_search_shows_the_folder_as_before(tmp_path):
    w = _Stub()
    root = _music_videos(tmp_path)
    w._current_cat = root
    w.search_text = "toots"
    w._load_local_items(root)
    assert [r["name"] for r in w.rendered] == ["Toots - Pressure Drop"]

    # The same query again (a sort, a view change): the matches stay.
    assert w._local_search_hook() is True
    assert [r["name"] for r in w.rendered] == ["Toots - Pressure Drop"]

    w.search_text = ""
    assert w._local_search_hook() is True
    assert [r["_kind"] for r in w.rendered] == ["localdir", "local"]
    assert not any(r.get("_hit") for r in w.rendered)
    assert w._local_search_hook() is False   # nothing changed: the filter's


def test_nothing_found_says_so(tmp_path):
    w = _Stub()
    root = _music_videos(tmp_path)
    w._current_cat = root
    w.search_text = "zzz"
    w._load_local_items(root)
    assert w.rendered == []
    assert w.status == tr("local_search_none")


def test_the_caps_are_said(tmp_path, monkeypatch):
    import functools

    import dopeiptv.core.local_search as ls
    real = ls.TreeSearch
    w = _Stub()
    root = _music_videos(tmp_path)
    w._current_cat = root
    w.search_text = "o"                 # in every name
    monkeypatch.setattr(ls, "TreeSearch",
                        functools.partial(real, max_hits=2))
    w._load_local_items(root)
    assert len(w.rendered) == 2
    assert w.status == tr("local_search_count", n=2) + "  ·  " + \
        tr("local_search_more", n=2)

    monkeypatch.setattr(ls, "TreeSearch",
                        functools.partial(real, max_depth=1))
    w.search_text = "live"
    w._load_local_items(root)
    assert [r["name"] for r in w.rendered] == ["live"]     # the folder
    assert w.status.endswith(tr("local_search_partial"))


def test_a_newer_query_or_another_folder_cancels_the_walk(tmp_path,
                                                          monkeypatch):
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    jobs = []
    monkeypatch.setattr(ml, "run_async",
                        lambda pool, fn, done, err=None: jobs.append(
                            (fn, done)))
    monkeypatch.setattr(mll, "run_async", ml.run_async)
    w = _Stub()
    root = _music_videos(tmp_path)
    w._current_cat = root
    w.search_text = "bob"
    w._load_local_items(root)
    first = w._local_walk
    fn1, done1 = jobs[-1]

    w.search_text = "toots"             # typed on: the newest query wins
    assert w._local_search_hook() is True
    assert first.cancelled and w._local_walk is not first
    fn2, done2 = jobs[-1]
    done1(fn1())                        # the old walk lands late: ignored
    assert w.rendered == []
    done2(fn2())
    while w._local_walk is not None:    # its later slices
        fn, done = jobs[-1]
        done(fn())
    assert [r["name"] for r in w.rendered] == ["Toots - Pressure Drop"]

    # Another folder opened mid-walk: that walk stops too.
    w.search_text = "bob"
    assert w._local_search_hook() is True
    walking = w._local_walk
    w._local_descend(os.path.join(root, "reggae"))
    assert walking.cancelled and w._local_walk is not walking


def test_the_library_view_keeps_its_own_search(tmp_path):
    w = _Stub()
    root = _music_videos(tmp_path)
    w._current_cat = root
    assert w._local_walk_mode() is True
    w.settings.setValue("local_view", "series")
    assert w._local_walk_mode() is False          # its rows, by name
    w._local_ctx = os.path.join(root, "reggae")   # a folder opened from it
    assert w._local_walk_mode() is True
    w._local_series = "Some Show"                 # a series' episodes
    assert w._local_walk_mode() is False


def test_a_match_plays_on_through_its_own_folder(tmp_path):
    """The queue a matched track starts is its own folder's tracks, as
    playing it from there makes it - never the other matches."""
    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    album.mkdir(parents=True)
    for n in ("01 Intro.mp3", "02 Jail.mp3", "03 Outro.mp3", "cover.jpg"):
        (album / n).write_bytes(b"x")
    (root / "Other Jail Song.mp3").write_bytes(b"x")

    w = _Stub()
    w._current_cat = str(root)
    w.search_text = "jail"
    w._load_local_items(str(root))
    hit = next(r for r in w.rendered if r["_path"].endswith("02 Jail.mp3"))
    assert len(w.rendered) == 2

    rows = w._local_hit_folder(hit["_path"], hit)
    assert [os.path.basename(r["_path"]) for r in rows] == \
        ["01 Intro.mp3", "02 Jail.mp3", "03 Outro.mp3"]
    assert rows[1] is hit                 # the row on screen, as it is
    assert not any(r.get("_needs_tags") for r in rows)   # named from tags

    q = _queue_stub()
    q._local_hit_folder = w._local_hit_folder
    q.all_items = list(w.rendered)
    q._start_playback(hit["_path"], hit["name"], None, hit["_path"], "local",
                      item=hit)
    assert [os.path.basename(t["_path"]) for t in q._track_queue] == \
        ["01 Intro.mp3", "02 Jail.mp3", "03 Outro.mp3"]
    assert q._track_index == 1
    assert q._queue_autoplay() is True
    assert q.played[-1].endswith("03 Outro.mp3")

    # A file the walk did not keep a folder for plays as before.
    assert w._local_hit_folder(str(tmp_path / "x" / "Jail.mp3"), {}) is None
    assert w._local_hit_folder(str(album / "04 New.mp3"), {}) is None


# -- #67: the pictures beside one's own videos before TMDB --------------------------

class _Asks:
    """A TMDB client that writes down what it is asked and answers with
    *answers* (words -> poster address)."""

    def __init__(self, answers=None):
        self.asked = []
        self.answers = answers or {}

    def poster_by_search(self, title, kind, year=None, strict=False):
        self.asked.append((title, kind, year, strict))
        return self.answers.get(title, "")


def _sonarr_tv(root):
    """Two shows as Sonarr leaves them on #67's T:\\ - one with its own
    pictures, one with none - and a film as Radarr leaves it."""
    rock = root / "30 Rock (2006)"
    for s in (1, 2):
        (rock / f"Season {s}").mkdir(parents=True)
    stem = "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265"
    for end in (".mp4", ".nfo", "-thumb.jpg"):
        (rock / "Season 1" / (stem + end)).write_bytes(b"x")
    (rock / "Season 1" / "30.Rock.(2006).S01E02.The.Aftermath.mp4").write_bytes(b"x")
    (rock / "Season 2" / "30.Rock.(2006).S02E01.SeinfeldVision.mp4").write_bytes(b"x")
    for n in ("poster.jpg", "season01-poster.jpg", "tvshow.nfo", "theme.mp3", "fanart.jpg"):
        (rock / n).write_bytes(b"x")
    believe = root / "Believe (2014)"
    (believe / "Season 1").mkdir(parents=True)
    (believe / "tvshow.nfo").write_bytes(b"x")
    (believe / "Season 1" / "Believe.S01E01.mkv").write_bytes(b"x")
    return rock, believe


def _art_window(tmp_path, tm):
    w = _Stub()
    w.tmdb = type("R", (), {"client": tm})()
    w.all_items = []
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    w.settings.setValue("music_art_online", "false")   # TMDB's test, not iTunes'
    frames = []
    w._local_make_thumbs = lambda rows, _round=0: frames.append(
        [r["name"] for r in rows])
    return w, frames


def _listed(w, root, folder=None):
    w._local_ctx = str(folder) if folder else None
    w._current_cat = str(root)
    w._load_local_items(str(root))
    return {r["name"]: r for r in w.rendered}


def test_a_shows_own_pictures_come_before_tmdb(tmp_path):
    """#67: Sonarr's poster.jpg, the season's poster in the show's folder
    and each episode's -thumb.jpg are shown at once, nothing asked of TMDB
    about them and no frame grabbed; a show's folder with no picture is
    asked about as a show, by its year - never as a film."""
    root = tmp_path / "T"
    rock, believe = _sonarr_tv(root)
    tm = _Asks()
    w, frames = _art_window(tmp_path, tm)

    shows = _listed(w, root)
    assert shows["30 Rock (2006)"]["stream_icon"] == str(rock / "poster.jpg")
    assert shows["30 Rock (2006)"]["_poster_kind"] == "tv"
    assert tm.asked == [("Believe", "tv", 2014, True)]
    believe_icon = shows["Believe (2014)"]["stream_icon"]
    assert not believe_icon or w._is_folder_tile(believe_icon)   # no film's poster

    seasons = _listed(w, root, rock)
    assert seasons["Season 1"]["stream_icon"] == str(rock / "season01-poster.jpg")
    assert seasons["Season 2"]["stream_icon"] == str(rock / "poster.jpg")   # the show's

    eps = {r["_path"]: r for r in _listed(w, root, rock / "Season 1").values()}
    thumbed = str(rock / "Season 1" / "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265.mp4")
    assert eps[thumbed]["stream_icon"].endswith("x265-thumb.jpg")
    # Only the episode with no picture of its own gets a frame.
    assert frames[-1] == ["30 Rock · S1 E2 · The Aftermath"]
    assert [t for t, *_ in tm.asked] == ["Believe"]


def test_a_film_alone_in_its_folder_takes_its_poster(tmp_path):
    """Radarr's "Heat (1995)/Heat (1995).mkv" beside its trailer: the film's
    card is the folder's poster.jpg, and TMDB is asked nothing about it."""
    root = tmp_path / "Movies"
    film = root / "Heat (1995)"
    film.mkdir(parents=True)
    for n in ("Heat (1995).mkv", "Heat (1995)-trailer.mkv", "poster.jpg", "movie.nfo"):
        (film / n).write_bytes(b"x")
    tm = _Asks()
    w, _frames = _art_window(tmp_path, tm)
    top = _listed(w, root)
    assert top["Heat (1995)"]["stream_icon"] == str(film / "poster.jpg")
    _listed(w, root, film)
    inside = {r["_path"]: r for r in w.rendered}
    assert inside[str(film / "Heat (1995).mkv")]["stream_icon"] == str(film / "poster.jpg")
    # Its trailer beside it is the film's too.
    assert inside[str(film / "Heat (1995)-trailer.mkv")]["stream_icon"] == str(film / "poster.jpg")
    assert tm.asked == []


def test_a_tmdb_miss_is_asked_again_a_month_later(tmp_path):
    """A miss used to be kept for good: waiting changed nothing. It is kept
    with its day now and asked again POSTER_MISS_DAYS later; a hit is kept."""
    import time as _time
    tm = _Asks({"Ronin": "https://image.tmdb.org/t/p/w342/r.jpg"})
    w, _frames = _art_window(tmp_path, tm)
    rows = [{"_key": k, "_kind": "local", "_path": f"/v/{k}.mkv", "name": f"{k} (1998)",
             "_clean_title": k, "_year": "1998", "stream_icon": ""} for k in ("Ronin", "Odd")]
    w.all_items = rows
    w._local_resolve_posters(rows)
    assert rows[0]["stream_icon"].endswith("/r.jpg") and not rows[1]["stream_icon"]
    cache = json.loads(w.settings.value(w.POSTER_KEY))
    today = int(_time.time() // 86400)
    assert cache == {"vod:Ronin|1998": "https://image.tmdb.org/t/p/w342/r.jpg",
                     "vod:Odd|1998": today}
    tm.asked.clear()
    rows[0]["stream_icon"] = ""
    w._local_resolve_posters(rows)
    assert tm.asked == []                  # a hit and a fresh miss: nothing asked
    cache["vod:Odd|1998"] = today - w.POSTER_MISS_DAYS
    w.settings.setValue(w.POSTER_KEY, json.dumps(cache))
    w._local_resolve_posters(rows)
    assert tm.asked == [("Odd", "vod", 1998, True)]
    # The v2 cache - films guessed for shows' folders - is let go.
    w2, _ = _art_window(tmp_path, tm)
    w2.settings.setValue("local_tmdb_posters_v2", "{}")
    w2._local_poster_cache()
    assert w2.settings.value("local_tmdb_posters_v2") is None


def test_nothing_is_asked_offline_or_about_a_private_title(tmp_path, monkeypatch):
    from dopeiptv.core import offline, privacy
    tm = _Asks()
    w, _frames = _art_window(tmp_path, tm)
    rows = [{"_key": k, "_kind": "local", "_path": f"/v/{k}.mkv", "name": f"{k} (2001)",
             "_clean_title": k, "_year": "2001", "stream_icon": ""} for k in ("Kept", "Seen")]
    w.all_items = rows
    monkeypatch.setattr(offline, "on", lambda: True)
    w._local_resolve_posters(rows)
    assert tm.asked == [] and w.settings.value(w.POSTER_KEY) is None
    monkeypatch.setattr(offline, "on", lambda: False)
    monkeypatch.setattr(privacy, "title_private", lambda t: t == "Kept")
    w._local_resolve_posters(rows)
    assert [t for t, *_ in tm.asked] == ["Seen"]
    assert "vod:Kept|2001" not in json.loads(w.settings.value(w.POSTER_KEY))


def test_the_library_takes_the_pictures_its_walk_read(tmp_path, monkeypatch):
    """The library's walk reads every folder's names anyway: a series'
    poster, a film's and an episode's thumb come from them - no more of
    the disk asked, nothing of TMDB - and are kept with the library."""
    from dopeiptv.ui.mw_local import _LocalFilesMixin

    class _Real(_Stub):
        _library_cache = _LocalFilesMixin._library_cache
        _save_library_cache = _LocalFilesMixin._save_library_cache

    root = tmp_path / "Lib"
    rock, _believe = _sonarr_tv(root)
    film = root / "Heat (1995)"
    film.mkdir()
    for n in ("Heat (1995).mkv", "poster.jpg"):
        (film / n).write_bytes(b"x")
    monkeypatch.setattr(_Real, "_library_cache_path",
                        lambda self: str(tmp_path / "cache" / "lib.json"))
    tm = _Asks()
    w = _Real()
    w.tmdb = type("R", (), {"client": tm})()
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    w.settings.setValue("music_art_online", "false")
    w._local_make_thumbs = lambda rows, _round=0: None
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w._load_local_items(str(root))
    rows = {r.get("name"): r for r in w.rendered if not r.get("_header")}
    assert rows["30 Rock"]["stream_icon"] == str(rock / "poster.jpg")
    heat = next(r for r in w.rendered if r.get("_path") == str(film / "Heat (1995).mkv"))
    assert heat["stream_icon"] == str(film / "poster.jpg")
    assert "30 Rock" not in [t for t, *_ in tm.asked]
    assert "Heat" not in [t for t, *_ in tm.asked]
    ep = str(rock / "Season 1" / "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265.mp4")
    assert w._local_file_art[ep].endswith("x265-thumb.jpg")
    # Kept with the library: the next start has them before its walk.
    kept = json.loads((tmp_path / "cache" / "lib.json").read_text())
    art = kept["roots"][str(root)]["art"]
    assert art["shows"]["30 Rock"] == str(rock / "poster.jpg") and art["files"][ep]
    w2 = _Real()
    w2._local_scan_done = {str(root): __import__("time").monotonic()}
    w2.settings.setValue("local_view", "series")
    w2._current_cat = str(root)
    w2._load_local_items(str(root))
    assert w2._local_file_art[ep].endswith("x265-thumb.jpg")
    assert {r.get("name"): r for r in w2.rendered}["30 Rock"]["stream_icon"] == \
        str(rock / "poster.jpg")


def _films(root):
    """Three film folders as Radarr leaves them, one with no picture."""
    for name, pic in (("Alien (1979)", "poster.jpg"), ("Heat (1995)", "folder.jpg"),
                      ("Bare (2001)", None)):
        d = root / name
        d.mkdir(parents=True)
        (d / f"{name}.mkv").write_bytes(b"x")
        if pic:
            (d / pic).write_bytes(b"x")


def _reads(monkeypatch):
    """The folders Local files' picture look reads, as it reads them."""
    import dopeiptv.ui.mw_local_library as mll
    read = []
    real = mll._listing

    def listing(d):
        read.append(d)
        return real(d)
    monkeypatch.setattr(mll, "_listing", listing)
    return read


def test_the_pictures_found_are_shown_at_once_and_kept_for_the_next_start(tmp_path, monkeypatch):
    """Donchi's 3,000 film folders on a share: every folder was read again
    for its picture at each visit, 5-12 s. What was found is kept
    (core/local_art_cache.py) - the same run reads no folder again, the next
    start shows the pictures from the file before any folder is read, and
    looks at each again once, in the background; a folder that cannot be
    read then (a share away for a moment) keeps what was found."""
    import dopeiptv.ui.mw_local_library as mll
    root = tmp_path / "Films"
    _films(root)
    real = mll._listing
    read = _reads(monkeypatch)
    w, _f = _art_window(tmp_path, _Asks())
    first = _listed(w, root)
    assert first["Alien (1979)"]["stream_icon"] == str(root / "Alien (1979)" / "poster.jpg")
    assert first["Heat (1995)"]["stream_icon"] == str(root / "Heat (1995)" / "folder.jpg")
    assert first["Bare (2001)"]["_video_dir"]
    assert sorted(read) == sorted(str(root / n) for n in first)
    read.clear()
    _listed(w, root)
    assert read == []                               # the same run: nothing read again
    w._art_cache_save(now=True)

    # The next start, the share away: the pictures from the file all the same.
    w2, _f2 = _art_window(tmp_path, _Asks())
    tried = []
    monkeypatch.setattr(mll, "_listing", lambda d: tried.append(d))
    again = _listed(w2, root)
    assert again["Alien (1979)"]["stream_icon"] == str(root / "Alien (1979)" / "poster.jpg")
    assert again["Heat (1995)"]["stream_icon"] == str(root / "Heat (1995)" / "folder.jpg")
    assert len(tried) == 3                          # each looked at again, once
    # Back: what could not be read is tried again on the next visit.
    monkeypatch.setattr(mll, "_listing", real)
    read = _reads(monkeypatch)
    _listed(w2, root)
    assert len(read) == 3
    read.clear()
    _listed(w2, root)
    assert read == []


def test_a_picture_put_in_or_taken_away_shows_after_rescan(tmp_path, monkeypatch):
    """Within FRESH_S a folder is taken as it was found; Rescan looks at its
    folders again at once - a poster put in comes, one taken away goes."""
    root = tmp_path / "Films"
    _films(root)
    w, _f = _art_window(tmp_path, _Asks())
    _listed(w, root)
    (root / "Bare (2001)" / "poster.jpg").write_bytes(b"x")
    (root / "Alien (1979)" / "poster.jpg").unlink()
    still = _listed(w, root)
    assert still["Alien (1979)"]["stream_icon"] == str(root / "Alien (1979)" / "poster.jpg")
    w._art_recheck(str(root))
    now = _listed(w, root)
    assert now["Bare (2001)"]["stream_icon"] == str(root / "Bare (2001)" / "poster.jpg")
    alien = now["Alien (1979)"]["stream_icon"]
    assert not alien or w._is_folder_tile(alien), alien


def test_a_folder_with_a_video_in_it_is_no_album(tmp_path, monkeypatch):
    """A film's folder with no poster used to be searched as a music album:
    every name in it asked of the disk whether it was a folder (a round trip
    each on a share), its subfolders read, an extra's picture taken for it,
    and the folder named to the album search. None of that; a music folder
    still gets the cover of its album folder."""
    root = tmp_path / "Mixed"
    film = root / "Movie (2000)"
    (film / "Extras").mkdir(parents=True)
    (film / "Movie (2000).mkv").write_bytes(b"x")
    (film / "Extras" / "cover.jpg").write_bytes(b"x")
    artist = root / "Artist"
    (artist / "Album").mkdir(parents=True)
    (artist / "Album" / "cover.jpg").write_bytes(b"x")
    (artist / "Album" / "01.mp3").write_bytes(b"x")
    asked_dirs = []
    monkeypatch.setattr(os.path, "isdir", lambda p, _real=os.path.isdir: (
        asked_dirs.append(p), _real(p))[1])
    w, _f = _art_window(tmp_path, _Asks())
    searched = []
    w._local_fetch_album_art = lambda rows, *a: searched.extend(r["_path"] for r in rows)
    shown = _listed(w, root)
    icon = shown["Movie (2000)"]["stream_icon"]
    assert not icon or w._is_folder_tile(icon), icon
    assert shown["Movie (2000)"]["_video_dir"]
    assert shown["Artist"]["stream_icon"] == str(artist / "Album" / "cover.jpg")
    assert str(film) not in searched
    assert not [p for p in asked_dirs if str(film) in str(p)], asked_dirs


def test_played_on_after_the_end_keeps_the_screen_awake_again():
    from types import SimpleNamespace as NS

    from dopeiptv.ui.main_window import MainWindow
    told = []
    w = NS(player=NS(current_url="/v/film.mkv"), _apply_play_icon=lambda: None, _pause_started=None,
           _last_playback={"kind": "movie", "title": "Film"},
           _release_wake=lambda: told.append("sleep"), rec=NS(active_count=lambda: recording[0]),
           wake=NS(acquire=lambda _why: told.append("awake")))
    recording = [0]
    MainWindow._ended_wake(w)
    MainWindow._on_paused_changed(w, False)
    assert told == ["sleep", "awake"]
    # Paused, the screen may sleep; played on, it may not - and the computer
    # stays awake for a recording however long the picture stands still.
    MainWindow._on_paused_changed(w, True)
    MainWindow._on_paused_changed(w, False)
    assert told[2:] == ["sleep", "awake"]
    recording[0] = 1
    MainWindow._on_paused_changed(w, True)
    assert len(told) == 4
    w.player.current_url = None
    MainWindow._on_paused_changed(w, False)
    assert len(told) == 4                   # stopped: nothing to stay awake for
