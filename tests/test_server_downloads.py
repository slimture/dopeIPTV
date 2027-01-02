"""What the person has downloaded, shared as a folder of the home server's
library (services/server_downloads.py): off until turned on, titles, plots,
seasons and posters from what the app kept, nothing adult or locked, never
for kids until ticked. Over real paired TLS."""
import json
import time

import pytest

from dopeiptv.core import app_folders
from dopeiptv.core import downloads as dl
from dopeiptv.services import server_downloads as sdl
from dopeiptv.services import server_library as sl
from tests import test_server_api as base
from tests.test_server_api import Client, _pair
from tests.test_server_library import PNG, _get, _share, _walked

served = base.served
LIB = "/api/v1/library"


def _one(root, rel, **info):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0123456789")
    path.with_name(path.name + dl.SIDECAR).write_text(json.dumps(
        {"format": 1, "source": "src1", "stream_id": rel, "added": 1_700_000_000, **info}), "utf-8")
    return path


@pytest.fixture
def house(served, tmp_path, monkeypatch):
    _home, api, _host, settings = served
    monkeypatch.setattr(app_folders, "cache", lambda: str(tmp_path / "cache"))
    monkeypatch.setattr(sl, "LOOK_S", 0.05)
    root = tmp_path / "Downloads"
    film = _one(root, "Movies/x1.mp4", kind="movie", title="The Lake", year="2011", plot="A summer.",
                category_id="5", category_name="Drama", poster="x1.poster.png")
    (film.parent / "x1.poster.png").write_bytes(PNG)
    for n in (2, 1):
        _one(root, f"Series/Harbour/e{n}.mkv", kind="episode", title=f"Harbour {n}", series_id="9",
             series_title="Harbour", series_plot="A town.", series_year="2019", season=1, episode=n,
             episode_title=f"Part {n}", series_category_id="7", series_category_name="Nordic")
    _one(root, "Movies/x2.mp4", kind="movie", title="Night", category_id="6", category_name="XXX")
    settings.setValue(dl.DIR_KEY, str(root))
    _share(settings)
    return api, settings, root


def _until(want, what):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if want():
            return
        time.sleep(0.02)
    raise AssertionError(what)


def test_downloads_are_shared_only_once_turned_on_with_what_the_app_knows(house):
    api, settings, root = house
    token = _pair(api)[0]
    phone = Client(api, token)
    time.sleep(0.3)
    assert not phone.call("GET", LIB)[2]["on"], "shared without a yes"
    settings.setValue(sdl.K_ON, "true")
    _walked(api, lambda s: s.films)
    (folder,) = phone.call("GET", LIB)[2]["folders"]
    assert folder["kind"] == "downloads" and folder["films"] == folder["series"] == 1
    assert not folder["videos"] and str(root) not in json.dumps(folder)
    (film,) = phone.call("GET", LIB + "/films")[2]["items"]
    assert (film["name"], film["year"], film["folder"]) == ("The Lake", "2011", folder["id"])
    assert phone.call("GET", f"{LIB}/items/{film['id']}")[2]["plot"] == "A summer."
    status, _h, picture = _get(api, token, film["poster"])
    assert status == 200 and picture[:2] == b"\xff\xd8"
    (show,) = phone.call("GET", LIB + "/series")[2]["items"]
    show = phone.call("GET", f"{LIB}/series/{show['id']}")[2]
    assert (show["name"], show["year"], show["plot"]) == ("Harbour", "2019", "A town.")
    assert [(e["episode"], e["name"]) for e in show["seasons_list"][0]["episodes"]] \
        == [(1, "Part 1"), (2, "Part 2")]
    assert _get(api, token, f"{LIB}/items/{film['id']}/file")[2] == b"0123456789"
    # A new one is there at once, one deleted is gone.
    new = _one(root, "Movies/x3.mp4", kind="movie", title="New", category_name="Drama")
    _until(lambda: len(api.library.snapshot().films) == 2, "a new download is not listed")
    new.unlink()
    _until(lambda: len(api.library.snapshot().films) == 1, "a deleted one still is")
    settings.setValue(sdl.K_ON, "false")
    _until(lambda: not phone.call("GET", LIB)[2]["on"], "still shared")
    assert phone.call("GET", f"{LIB}/items/{film['id']}/file")[0] == 404


def test_nothing_adult_or_locked_and_not_through_a_folder_around_it_either(house):
    api, settings, root = house
    settings.setValue(sdl.K_ON, "true")
    _share(settings, (root.parent, False))
    snap = _walked(api, lambda s: s.films)
    assert [f.title for f in snap.films] == ["The Lake"] and not snap.videos and len(snap.series) == 1
    settings.setValue("category_overrides_src1", json.dumps(
        {"vod": {"5": {"locked": True}}, "series": {"7": {"locked": True}}}))
    _until(lambda: not api.library.snapshot().items, "a locked category's titles are still shared")
    # The very folder shared by hand too: once, as the downloads.
    settings.setValue("category_overrides_src1", "")
    _share(settings, (root, True))
    _until(lambda: [f.kind for f in api.library.snapshot().folders] == ["downloads"], "listed twice")


def test_a_kids_device_sees_them_only_once_ticked(house):
    api, settings, _root = house
    settings.setValue(sdl.K_ON, "true")
    _walked(api, lambda s: s.films)
    kid = Client(api, _pair(api, kids=True)[0])
    assert kid.call("GET", LIB + "/films")[2]["items"] == []
    settings.setValue(sdl.K_KIDS, "true")
    _walked(api, lambda s: s.folders and s.folders[0].kids)
    assert [f["name"] for f in kid.call("GET", LIB + "/films")[2]["items"]] == ["The Lake"]


def test_no_download_yet_is_no_fault(served, tmp_path, monkeypatch):
    _home, api, _host, settings = served
    settings.setValue(dl.DIR_KEY, str(tmp_path / "none"))
    settings.setValue(sdl.K_ON, "true")
    settings.setValue(sl.K_MUSIC, "true")
    _share(settings)
    _walked(api, lambda s: s.folders)
    scan = api.library.music_status(api.library.snapshot())
    assert scan["ready"] and not scan["failed"]


def test_a_download_done_while_the_folder_is_read_is_there_at_once(house, monkeypatch):
    api, settings, root = house
    scan = dl.scan_folder
    done = []

    def slow(path):
        found = list(scan(path))
        if not done:
            done.append(_one(root, "Movies/x3.mp4", kind="movie", title="New", category_name="Drama"))
        return found
    monkeypatch.setattr(dl, "scan_folder", slow)
    settings.setValue(sdl.K_ON, "true")
    _until(lambda: len(api.library.snapshot().films) == 2, "a new download is not listed")


def test_downloads_on_a_drive_that_is_away_stay_listed_but_none_locked_since(house, monkeypatch):
    from dopeiptv.core import whole_listing
    api, settings, root = house
    at = ["drive"]
    monkeypatch.setattr(whole_listing, "mount_of", lambda _p: at[0])
    settings.setValue(sdl.K_ON, "true")
    _walked(api, lambda s: s.films and s.series)
    away = root.with_name("Away")
    at[0] = "/"
    root.rename(away)
    shelf = api.library
    _until(lambda: shelf._gone and not shelf.snapshot().walking, "never looked")
    assert len(shelf.snapshot().films) == len(shelf.snapshot().series) == 1
    settings.setValue("category_overrides_src1", json.dumps({"vod": {"5": {"locked": True}}}))
    _until(lambda: not shelf.snapshot().films, "a title locked since is listed")
    at[0] = "drive"
    away.rename(root)
    _until(lambda: shelf.snapshot().series and not shelf._gone, "not read as it came back")
    assert not shelf.snapshot().films
