"""What lies in a show's folder is the show's (#92, #93), and names sort as a
person sorts them (#91): core/library's walk, core/local_listing.natural."""
from __future__ import annotations

import os

import pytest

from dopeiptv.core import library, tv_library
from dopeiptv.core import local_listing as ll
from dopeiptv.services import server_library


def _put(root, *paths):
    for p in paths:
        f = root / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")


def _walk(root):
    state = library.new_walk(str(root))
    while not library.walk_slice(state)[0]:
        pass
    return state


ALLO = "'Allo 'Allo! (1984)"


def _allo(root):
    _put(root, f"{ALLO}/tvshow.nfo", f"{ALLO}/poster.jpg", f"{ALLO}/theme.mp3",
         f"{ALLO}/Gag reel.mkv",
         f"{ALLO}/Season 1/'Allo 'Allo! - S01E01 - The British Are Coming.mkv",
         f"{ALLO}/Season 1/Making of.mkv", f"{ALLO}/Season 1/soundtrack.mp3")


def test_a_show_is_one_row_with_its_extras_and_no_shelf_of_music(tmp_path):
    _allo(tmp_path)
    state = _walk(tmp_path)
    assert list(state["series"]) == ["'Allo 'Allo!"]
    assert state["collections"] == {} and state["albums"] == {} and state["movies"] == []
    extras = state["extras"]["'Allo 'Allo!"]
    assert sorted(os.path.basename(p) for p in extras) == ["Gag reel.mkv", "Making of.mkv"]


def test_a_film_of_its_own_in_a_shows_folder_stays_a_film(tmp_path):
    _put(tmp_path, "Firefly (2002)/Season 1/Firefly.S01E01.mkv", "Firefly (2002)/Serenity (2005).mkv",
         "Firefly (2002)/Firefly (2002) Gag reel.mkv")
    state = _walk(tmp_path)
    assert [r["_clean_title"] for r in state["movies"]] == ["Serenity"]
    assert len(state["extras"]["Firefly"]) == 1


def test_nothing_is_lost_where_no_episode_says_whose_folder_it_is(tmp_path):
    """A lecture series, a podcast in "Season 1": the folder looks like a
    show's and holds no episode - its videos and its music stay in sight."""
    _put(tmp_path, "Talks/Season 1/First.mkv", "Podcast/Season 1/one.mp3", "Podcast/Season 1/two.mp3")
    state = _walk(tmp_path)
    assert list(state["collections"]) == ["Talks"] and state["extras"] == {}
    assert [(os.path.basename(d), a["n"]) for d, a in state["albums"].items()] == [("Season 1", 2)]


def test_a_cut_walk_loses_nothing_it_read(tmp_path, monkeypatch):
    _put(tmp_path, "Talks/Season 1/First.mkv")
    monkeypatch.setattr(library, "FILES_MAX", 1)
    assert list(_walk(tmp_path)["collections"]) == ["Talks"]


def test_episodes_loose_in_a_folder(tmp_path):
    """The folder named as its show is the show's; a mixed one is nobody's:
    its music and its other videos stay as they were."""
    _put(tmp_path, "30 Rock (2006)/30.Rock.S01E01.mkv", "30 Rock (2006)/Bloopers.mkv",
         "Downloads/Coast.S01E01.mkv", "Downloads/cat.mkv", "Downloads/song.mp3")
    state = _walk(tmp_path)
    assert list(state["extras"]) == ["30 Rock"]
    assert list(state["collections"]) == ["Downloads"]
    assert [os.path.basename(d) for d in state["albums"]] == ["Downloads"]


def test_a_films_theme_tune_is_no_album(tmp_path):
    _put(tmp_path, "Heat (1995)/Heat (1995).mkv", "Heat (1995)/theme.mp3",
         "Heat (1995)/theme-music/a.mp3", "Album/theme.mp3", "Album/02.mp3")
    assert [(os.path.basename(d), a["n"]) for d, a in _walk(tmp_path)["albums"].items()] == [("Album", 2)]


def test_a_collections_cover_is_its_own_however_the_walk_writes_its_path(tmp_path):
    """On Windows the walk said "T:/Show" and the root "T:\\", so no cover
    was found (#93); "Show" also took the cover of "Show 2"."""
    _put(tmp_path, "Trip/a.mp4", "Trip/folder.jpg", "Trip/Zoo/b.mp4", "Trip/Zoo/folder.jpg",
         "Trip 2/c.mp4", "Trip 2/folder.jpg", "Bare/d.mp4", "Bare 2/folder.jpg")
    odd = str(tmp_path.parent) + "//" + tmp_path.name
    covers = _walk(odd)["covers"]
    assert {k: os.path.normpath(v) for k, v in covers.items()} == {
        "Trip": str(tmp_path / "Trip" / "folder.jpg"), "Trip 2": str(tmp_path / "Trip 2" / "folder.jpg")}


@pytest.mark.parametrize("stem, tag", [
    ("Show.S01E02E03.mkv", (1, 2)), ("Show S01E02-E03", (1, 2)), ("Show.S01.E02.x", (1, 2)),
    ("Show S1 E2", (1, 2)), ("Show 1x02", (1, 2)), ("Movies 1080", None), ("Class1 e2e", None)])
def test_episode_tags(stem, tag):
    got = library.episode_info(stem)
    assert (got and got[:2]) == tag


def test_the_extras_are_still_with_the_videos_elsewhere(tmp_path):
    """TV mode's and the home server's page of a show know episodes alone."""
    _allo(tmp_path)
    videos = tv_library.from_entry(tv_library.walk(str(tmp_path)), str(tmp_path))
    assert sorted(r["name"] for r in videos.videos) == ["Gag reel", "Making of"]
    folder = server_library.Folder("f", str(tmp_path), "TV", kids=False)

    class Ids:
        def of(self, kind, key):
            return kind + key
    films, shows, others = server_library.found_in(folder, _walk(tmp_path), Ids())
    assert films == [] and [len(s.episodes) for s in shows] == [1]
    assert {(v.title, v.collection) for v in others} == {("Gag reel", ALLO), ("Making of", ALLO)}


def test_names_sort_with_their_numbers_by_size():
    names = ["10", "2012", "1", "2", "21", "3", "a10", "A9", "007", "b"]
    assert sorted(names, key=ll.natural) == ["1", "2", "3", "007", "10", "21", "2012", "A9", "a10", "b"]
    assert sorted(["1" * 9000, "2"], key=ll.natural)[0] == "2"       # never an int
    assert sorted(["x01", "x1"], key=ll.natural) == ["x01", "x1"]    # told apart


def test_a_folder_is_read_and_ordered_so(tmp_path):
    _put(tmp_path, "10/x", "2/x", "Show 10.mkv", "Show 9.mkv")
    listing = ll.FolderListing(str(tmp_path), (".mkv",))
    listing.step(5)
    assert [os.path.basename(i.path) for i in listing.take()] == ["2", "10", "Show 9.mkv", "Show 10.mkv"]
    rows = [{"name": n, "_kind": "local"} for n in ("e10", "e9")]
    assert [r["name"] for r in ll.order_rows(rows, ll.NAME)] == ["e9", "e10"]
    assert [n for n, _p in ll.roots_in_order(["/v/Disk 10", "/v/Disk 2"])] == ["Disk 2", "Disk 10"]


def test_a_frame_that_is_gone_is_let_go_of(tmp_path, monkeypatch):
    """A cached row pointing at a frame no longer there stood blank for good."""
    from dopeiptv.core import workers
    from dopeiptv.ui.mw_local_library import _LocalLibraryMixin
    monkeypatch.setattr(workers, "default_image_cache_dir", lambda sub="images": tmp_path / sub)
    _put(tmp_path, "thumbs/here.jpg")
    look = _LocalLibraryMixin._frame_gone()
    thumbs = str(tmp_path / "thumbs") + os.sep
    assert look({"stream_icon": thumbs + "here.jpg"})["stream_icon"].endswith("here.jpg")
    assert look({"stream_icon": thumbs + "gone.jpg"})["stream_icon"] == ""
    for kept in ("https://x.test/a.jpg", str(tmp_path / "Film" / "poster.jpg")):
        assert look({"stream_icon": kept})["stream_icon"] == kept


def test_a_share_that_does_not_answer_leaves_the_other_pictures(tmp_path, monkeypatch):
    """#93: on Windows asking a share that is away raises; every picture was
    refused with it, the app's own thumbnails too. The folder a picture lies in
    is asked first and the share not at all."""
    from dopeiptv.core import picture_files
    _put(tmp_path, "cache/a.jpg", "elsewhere/b.jpg")
    share, asked, real = str(tmp_path / "share"), [], os.path.realpath
    monkeypatch.setattr(picture_files, "_roots", {"local": (share,), "cache": (str(tmp_path / "cache"),)})

    def realpath(p, **kw):
        asked.append(str(p))
        if str(p).startswith(share):
            raise OSError(1326, "the share is away")
        return real(p, **kw)
    monkeypatch.setattr(picture_files.os.path, "realpath", realpath)
    assert picture_files.read(str(tmp_path / "cache" / "a.jpg")) == b"x"
    assert share not in asked
    (tmp_path / "cache" / "out.jpg").symlink_to(tmp_path / "elsewhere" / "b.jpg")
    monkeypatch.setattr(picture_files.os, "getuid", lambda: -1)     # not the person's own link
    assert picture_files.read(str(tmp_path / "cache" / "out.jpg")) is None and share in asked


def test_the_log_says_why_a_picture_was_not_read(tmp_path, monkeypatch):
    from dopeiptv.core import picture_files
    monkeypatch.setattr(picture_files, "_roots", {"t": (str(tmp_path),)})
    _put(tmp_path, "a.jpg")
    (tmp_path / "d.jpg").mkdir()
    assert picture_files.why_not(str(tmp_path / "gone.jpg")) == "not there"
    assert picture_files.why_not(str(tmp_path / "d.jpg")) == "no plain file"
    assert "none of" in picture_files.why_not("/etc/hostname")
