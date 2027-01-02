"""What the server found in its shared folders is there as soon as it answers:
kept over a restart (core/library_kept.py), given while the folders are read
anew, and whole though one folder in them could not be opened. Over real
paired TLS; nothing of the app's own pages is opened."""
import errno
import json
import os
import threading
import time

import pytest

from dopeiptv.core import app_folders, library_kept, whole_listing
from dopeiptv.services import server_library as sl
from tests import test_server_api as base
from tests.test_server_api import Client, _pair
from tests.test_server_library import _share, _walked

served = base.served
MUSIC = "/api/v1/music/"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(app_folders, "cache", lambda: str(tmp_path / "cache"))
    return tmp_path / "cache" / "meta"


@pytest.fixture
def house(served, tmp_path, cache):
    _home, api, _host, settings = served
    root = tmp_path / "Shared"
    for name in ("Films/A Film (2020).mkv", "A Show/A Show S01E01.mkv", "Band/Album/01 One.flac",
                 "Band/Album/02 Two.flac"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fLaC")
    settings.setValue(sl.K_MUSIC, "true")
    _share(settings, (root, False))
    _walked(api, lambda s: s.music and len(s.music.files) == 2 and s.films and s.series)
    return api, settings, root


def _until(want, what):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if want():
            return
        time.sleep(0.02)
    raise AssertionError(what)


def _restarted(api):
    """The server's library as a new start has it."""
    api.library.stop(10)
    api.library = sl.Shelf(api, api.library.ids)
    api.library.start()
    return api.library


def test_music_and_films_are_there_before_the_folders_are_read_again(house, monkeypatch):
    api, _settings, _root = house
    reading, go_on = threading.Event(), threading.Event()
    walk = sl.Shelf._walk

    def slow(self, folder, folders):
        reading.set()
        assert go_on.wait(20)
        return walk(self, folder, folders)
    monkeypatch.setattr(sl.Shelf, "_walk", slow)
    was = set(api.library.snapshot().items)
    shelf = _restarted(api)
    try:
        assert reading.wait(5)
        phone = Client(api, _pair(api)[0])
        page = phone.call("GET", MUSIC + "tracks")[2]
        assert page["total"] == 2 and not page["walking"], page
        scan = phone.call("GET", MUSIC + "status")[2]
        assert scan["ready"] and scan["refreshing"] and not scan["walking"] and not scan["failed"]
        films = phone.call("GET", "/api/v1/library")[2]
        assert films["folders"][0]["films"] == films["folders"][0]["series"] == 1
        assert set(shelf.snapshot().items) == was, "the same ids as before"
    finally:
        go_on.set()
    _until(lambda: not shelf.snapshot().walking, "never read")
    scan = phone.call("GET", MUSIC + "status")[2]
    assert scan["ready"] and not scan["refreshing"] and scan["tracks"] == 2


def test_films_do_not_wait_for_the_songs(served, tmp_path, cache, monkeypatch):
    from dopeiptv.core import audiotags
    _home, api, _host, settings = served
    root = tmp_path / "Shared"
    root.mkdir()
    (root / "A Film (2020).mkv").write_bytes(b"film")
    (root / "song.flac").write_bytes(b"fLaC")
    reading, go_on = threading.Event(), threading.Event()

    def probe(_path):
        reading.set()
        assert go_on.wait(20)
        return audiotags.Probe({"artist": "Test"})
    monkeypatch.setattr(audiotags, "probe", probe)
    settings.setValue(sl.K_MUSIC, "true")
    _share(settings, (root, False))
    api.library.look()
    try:
        assert reading.wait(10)
        assert len(api.library.snapshot().films) == 1
        scan = Client(api, _pair(api)[0]).call("GET", MUSIC + "status")[2]
        assert scan["walking"] and not scan["ready"] and not scan["refreshing"]
    finally:
        go_on.set()


def test_one_folder_that_cannot_be_opened_is_left_out_and_the_rest_is_whole(house, monkeypatch):
    api, _settings, root = house
    closed, code = str(root / "Closed"), [errno.EACCES]
    os.mkdir(closed)
    scandir = os.scandir

    def opened(path="."):
        if str(path) == closed:
            raise OSError(code[0], "no", closed)
        return scandir(path)
    monkeypatch.setattr(os, "scandir", opened)
    shelf = api.library

    monkeypatch.setattr(sl, "_AGAIN_S", (0.0, 0.0))

    def again():
        before = shelf.snapshot().version
        _walked(api, lambda s: s.version != before)
        return shelf.music_status(shelf.snapshot())
    scan = again()
    assert scan["ready"] and not scan["failed"] and scan["tracks"] == 2 and scan["left_out"] == 1
    assert shelf.left_out() == [closed]
    assert closed not in json.dumps(shelf.summary()), "a path on the server's page"
    from dopeiptv.ui.set_library import music_text
    assert "1" in music_text(scan).splitlines()[-1]
    # The share itself on its way out: what was found is not all there is.
    code[0] = errno.EIO
    scan = again()
    assert scan["failed"] and not scan["ready"] and not scan["left_out"]
    os.rmdir(closed)
    scan = again()
    assert scan["ready"] and not scan["left_out"] and not shelf.left_out()


def test_the_music_folder_silent_for_a_moment_takes_no_music_away(house, monkeypatch):
    """The films were read, the folder with the music did not answer: the
    phone had no music at all for half an hour."""
    api, _settings, root = house
    band, silent = str(root / "Band"), [0]
    scandir = os.scandir

    def opened(path="."):
        if str(path) == band and silent[0]:
            silent[0] -= 1
            raise OSError(errno.ETIMEDOUT, "no answer", band)
        return scandir(path)
    monkeypatch.setattr(os, "scandir", opened)
    monkeypatch.setattr(sl, "_AGAIN_S", (0.0, 0.0))
    monkeypatch.setattr(sl, "LOOK_S", 0.05)
    shelf = api.library

    def again():
        before = shelf.snapshot().version
        _walked(api, lambda s: s.version != before)
        return shelf.music_status(shelf.snapshot())
    silent[0] = 2                               # it answers the third time
    scan = again()
    assert scan["ready"] and scan["tracks"] == 2
    monkeypatch.setattr(sl, "_SOON_S", (1.0,))
    silent[0] = 3                               # not in this reading at all
    scan = again()
    assert scan["failed"] and scan["tracks"] == 2, "the songs known before went"
    phone = Client(api, _pair(api)[0])
    assert phone.call("GET", MUSIC + "tracks")[2]["total"] == 2
    # Read again soon, by itself.
    _until(lambda: shelf.music_status(shelf.snapshot())["ready"], "not tried again")
    # Never read before: what was left out may be all the music there is.
    shelf.stop(10)
    library_kept.forget_all()
    silent[0] = 3
    monkeypatch.setattr(sl, "_SOON_S", (600.0,))
    api.library = shelf = sl.Shelf(api, shelf.ids)
    shelf.start()
    _until(lambda: shelf.snapshot().films and not shelf.snapshot().walking, "never read")
    scan = shelf.music_status(shelf.snapshot())
    assert scan["failed"] and not scan["ready"] and not scan["tracks"]


def test_a_drive_that_comes_back_has_its_list_at_once(house, monkeypatch):
    """A server that starts before its network drive is connected."""
    api, _settings, root = house
    away = root.with_name("Away")
    root.rename(away)
    shelf = _restarted(api)
    _until(lambda: shelf.music_status(shelf.snapshot())["failed"]
           and not shelf.snapshot().walking, "never looked")
    assert not shelf.snapshot().items
    go_on = threading.Event()
    walk = sl.Shelf._walk
    monkeypatch.setattr(sl.Shelf, "_walk", lambda *a: go_on.wait(20) and walk(*a))
    away.rename(root)
    shelf.look()
    try:
        _until(lambda: shelf.snapshot().films and shelf.snapshot().music.files, "its list is not back")
        assert shelf.snapshot().walking
    finally:
        go_on.set()
    _until(lambda: shelf.music_status(shelf.snapshot())["ready"]
           and not shelf.snapshot().walking, "never read")


def test_a_hidden_recording_and_a_folder_no_longer_shared_leave_nothing_kept(house, cache):
    api, settings, _root = house
    assert len(list(cache.glob("shared_*.json"))) == len(list(cache.glob("music_f_*.json"))) == 1
    (cache / "music_away.json").write_text("{}")        # the app's own Music's
    library_kept.forget_all()
    assert not list(cache.glob("shared_*.json")) and list(cache.glob("music_f_*.json"))
    _share(settings)
    api.library.look()
    _until(lambda: not list(cache.glob("music_f_*.json")), "the tags of a folder shared no more")
    assert (cache / "music_away.json").exists()
    library_kept.save("f_" + "0" * 20, {"films": []})
    assert list(cache.glob("shared_*.json"))
    library_kept.forget_all()
    assert not list(cache.glob("shared_*.json"))


def test_a_kept_list_names_nothing_outside_its_folder(house, cache, tmp_path):
    api, _settings, root = house
    (path,) = cache.glob("shared_*.json")
    data = json.loads(path.read_text("utf-8"))
    folder = api.library.snapshot().folders[0]
    assert len(sl.found_kept(folder, data)[0]) == 1
    outside = str(tmp_path / "secret.mkv")
    for bad in (outside, str(root) + "/../secret.mkv", "", 7, None, str(root)):
        data["films"][0]["path"] = bad
        assert sl.found_kept(folder, data)[0] == [], bad
    data["films"] = [3, None, {}, []]
    assert sl.found_kept(folder, data)[0] == []
    assert sl.found_kept(folder, {**data, "root": str(tmp_path)}) is None
    from dopeiptv.services import server_music
    assert server_music.kept(api.library, folder, [[outside, ""], [7, 7], "x", []]) == []
    for raw in (b"", b"{", b"[]", b'{"v": 99}'):
        path.write_bytes(raw)
        assert library_kept.load(folder.fid) is None
    assert library_kept.load("../x") is None and not library_kept.save("../x", {})


@pytest.fixture
def drive(house, monkeypatch):
    """The shared folder as a drive of its own, mounted or not."""
    _api, _settings, root = house
    at = ["drive"]
    monkeypatch.setattr(whole_listing, "mount_of", lambda _p: at[0])
    monkeypatch.setattr(sl, "LOOK_S", 0.05)
    _api.library.rescan()
    fid = _api.library.snapshot().folders[0].fid
    _until(lambda: _api.library._mounts.get(fid) == "drive", "its place is not known")
    return _api, root, fid, at


def _listed(api):
    snap = api.library.snapshot()
    return len(snap.films), len(snap.series), len(snap.music.files)


def _read_once(api):
    before = api.library.snapshot().version
    _walked(api, lambda s: s.version != before)


def _kept(fid):
    data = library_kept.load(fid)
    return len(data["films"]), len(data["series"]), len(data["songs"])


@pytest.mark.parametrize("left", [True, False], ids=["an empty mount point", "no folder"])
def test_a_drive_unmounted_takes_nothing_off_the_lists(drive, left):
    api, root, fid, at = drive
    away = root.with_name("Away")
    root.rename(away)
    at[0] = "/"
    if left:
        root.mkdir()
    _read_once(api)
    assert _listed(api) == (1, 1, 2) == _kept(fid)
    assert api.library.music_status(api.library.snapshot())["failed"], "said to be whole"
    if left:
        root.rmdir()
    (away / "New (2021).mkv").write_bytes(b"x")
    away.rename(root)
    at[0] = "drive"
    _until(lambda: _listed(api) == (2, 1, 2) and not api.library.snapshot().walking,
           "not read as it came back")
    _until(lambda: _kept(fid) == (2, 1, 2), "not kept")


def test_a_folder_the_person_emptied_becomes_empty(drive):
    import shutil
    api, root, fid, _at = drive
    for d in list(root.iterdir()):
        shutil.rmtree(d)
    _read_once(api)
    assert _listed(api) == (0, 0, 0)
    _until(lambda: _kept(fid) == (0, 0, 0), "the old list is kept")


def test_a_library_moved_to_another_disk_is_read_as_it_is_there(drive):
    import shutil
    api, root, fid, at = drive
    shutil.rmtree(root / "A Show")
    at[0] = "/"
    _read_once(api)
    assert _listed(api) == (1, 0, 2)
    _until(lambda: _kept(fid) == (1, 0, 2), "not kept")


def test_a_share_gone_while_its_songs_are_read_loses_none(drive, cache, monkeypatch):
    from dopeiptv.core import music
    from dopeiptv.services import server_music
    api, root, fid, at = drive
    inside, away = server_music._inside, root.with_name("Away")

    def gone(folder, path):
        if path.endswith("02 Two.flac") and root.exists():
            root.rename(away)
            at[0] = "/"
        return inside(folder, path) or path.endswith(".flac")
    monkeypatch.setattr(server_music, "_inside", gone)
    _read_once(api)
    tags = str(cache / f"music_{fid}.json")
    assert away.exists() and _listed(api) == (1, 1, 2) == _kept(fid)
    assert len(music.load(tags)[0]) == 2
    monkeypatch.setattr(server_music, "_inside", inside)
    away.rename(root)
    at[0] = "drive"
    _until(lambda: not api.library.music_status(api.library.snapshot())["failed"],
           "not read as it came back")
    assert _listed(api) == (1, 1, 2)


def test_sharing_turned_off_is_off_while_the_songs_are_read(house, tmp_path, monkeypatch):
    """Off took effect as the reading ended: on a large share, minutes."""
    from dopeiptv.core import audiotags
    api, settings, root = house
    other = tmp_path / "Other"
    other.mkdir()
    (other / "Else (2001).mkv").write_bytes(b"x")
    (root / "Band" / "Album" / "03 Three.flac").write_bytes(b"fLaC")
    reading, go_on = threading.Event(), threading.Event()

    def probe(_path):
        reading.set()
        assert go_on.wait(20)
        return audiotags.Probe({"artist": "Test"})
    monkeypatch.setattr(audiotags, "probe", probe)
    _share(settings, (other, False), (root, False))
    phone, child = Client(api, _pair(api)[0]), Client(api, _pair(api, kids=True)[0])
    api.library.rescan()

    def films(c):
        return sorted(f["name"] for f in c.call("GET", "/api/v1/library/films")[2].get("items", ()))
    try:
        assert reading.wait(10)
        assert films(phone) == ["A Film", "Else"] and films(child) == []
        _share(settings, (other, True), (root, False))
        api.library.look()
        assert films(child) == ["Else"]
        _share(settings, (other, False))
        api.library.look()
        assert films(phone) == ["Else"] and films(child) == []
        assert phone.call("GET", MUSIC + "tracks")[2]["total"] == 0
        assert phone.call("GET", "/api/v1/library/series")[2]["total"] == 0
        _share(settings, on=False)
        api.library.look()
        assert phone.call("GET", "/api/v1/library")[2] == {"on": False, "walking": False, "folders": []}
        assert phone.call("GET", "/api/v1/library/films")[0] == 404
        assert not api.library.on
    finally:
        go_on.set()
