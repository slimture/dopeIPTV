"""The pictures media managers leave beside a person's own videos
(core/local_art.py, #67): found by name in a folder's listing - Kodi's,
which Sonarr and Radarr write, Plex's, Jellyfin's and Emby's -, nothing read
here."""
from __future__ import annotations

import os

from dopeiptv.core import local_art
from dopeiptv.core.local_art import Names, season_number, show_folder

VIDEO = (".mkv", ".mp4", ".avi", ".ts")

#: The show folder donchi40 listed on #67, as Sonarr wrote it.
SONARR_SHOW = ["backdrop2.jpg", "banner.jpg", "clearart.png", "clearlogo.png", "fanart.jpg",
               "landscape.jpg", "poster.jpg", "Season 0", "Season 1", "Season 2", "Season 7",
               "season-specials-poster.jpg", "season01-poster.jpg", "season02-poster.jpg",
               "season05-banner.jpg", "series.xml", "theme.mp3", "thumb.jpg", "tvshow.nfo"]
#: One of its seasons.
SONARR_SEASON = ["30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265-thumb.jpg",
                 "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265.en.srt",
                 "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265.mp4",
                 "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265.nfo",
                 "30.Rock.(2006).S01E02.The.Aftermath.WEBRip-1080p.x265.mp4"]


def test_a_season_is_told_by_its_folders_name():
    assert season_number("Season 1") == 1
    assert season_number("Season 01") == 1
    assert season_number("season_12") == 12
    assert season_number("S03") == 3
    assert season_number("Staffel 2") == 2
    assert season_number("Säsong 4") == 4
    assert season_number("Series 2") == 2
    assert season_number("Season 0") == 0
    assert season_number("Specials") == 0
    for other in ("Movies", "Season", "Seasons 1-3", "2006", "S", "Extras", "", None, 5):
        assert season_number(other) is None, other


def test_an_episodes_show_folder_is_above_its_season():
    ep = os.path.join("tv", "30 Rock (2006)", "Season 1", "ep.mp4")
    assert show_folder(ep) == os.path.join("tv", "30 Rock (2006)")
    flat = os.path.join("tv", "Dept Q", "Dept.Q.S01E01.mkv")
    assert show_folder(flat) == os.path.join("tv", "Dept Q")


def test_a_folders_own_picture_and_a_seasons():
    show = Names(SONARR_SHOW)
    assert show.folder() == "poster.jpg"
    assert show.season(1) == "season01-poster.jpg"
    assert show.season(0) == "season-specials-poster.jpg"
    assert show.season(5) is None          # a banner is not a poster
    assert show.season(7) is None
    assert show.is_show() and show.is_video_folder()
    # Jellyfin's and Plex's names, and the album's that came before.
    assert Names(["Folder.JPG"]).folder() == "Folder.JPG"
    assert Names(["cover.png", "poster.jpg"]).folder() == "cover.png"
    assert Names(["season2.png"]).season(2) == "season2.png"
    assert Names(["Season02-poster.JPEG"]).season(2) == "Season02-poster.JPEG"
    assert Names(["fanart.jpg", "banner.jpg"]).folder() is None


def test_what_makes_a_folder_a_shows():
    assert Names(["tvshow.nfo"]).is_show()
    assert Names(["Season 1", "Season 2"]).is_show()          # no nfo (tor1's)
    assert Names(["S01", "S02"]).is_show()
    # One short name alone could be a show of its own in a folder of shows.
    assert not Names(["Specials", "30 Rock (2006)"]).is_show()
    assert not Names(["S01"]).is_show()
    assert Names(["season01-poster.jpg"]).is_show()
    assert not Names(["Heat (1995).mkv", "movie.nfo", "poster.jpg"]).is_show()
    assert Names(["Heat (1995).mkv", "movie.nfo"]).is_video_folder()
    assert not Names(["01 Song.flac", "cover.jpg"]).is_video_folder()


def test_an_episode_takes_its_own_thumb_never_the_folders():
    season = Names(SONARR_SEASON + ["folder.jpg"])
    ep = "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265.mp4"
    assert season.for_video(ep, True, VIDEO) == \
        "30.Rock.(2006).S01E01.Pilot.WEBRip-1080p.x265-thumb.jpg"
    # No thumb beside it: no picture - a frame of its own, not the season's.
    assert season.for_video("30.Rock.(2006).S01E02.The.Aftermath.WEBRip-1080p.x265.mp4",
                            True, VIDEO) is None
    assert Names(["S01E01.mkv", "S01E01.jpg"]).for_video("S01E01.mkv", True, VIDEO) == "S01E01.jpg"


def test_a_film_takes_its_poster_and_alone_its_folders():
    radarr = Names(["Heat (1995).mkv", "Heat (1995)-trailer.mkv", "Heat (1995).nfo",
                    "poster.jpg", "fanart.jpg", "sample.mkv"])
    assert radarr.for_video("Heat (1995).mkv", False, VIDEO) == "poster.jpg"
    # Its trailer and its sample are the film's.
    assert radarr.for_video("Heat (1995)-trailer.mkv", False, VIDEO) == "poster.jpg"
    assert radarr.for_video("sample.mkv", False, VIDEO) == "poster.jpg"
    own = Names(["Heat.1995.mkv", "Heat.1995-poster.png", "Heat.1995-thumb.jpg", "folder.jpg"])
    assert own.for_video("Heat.1995.mkv", False, VIDEO) == "Heat.1995-poster.png"
    plex = Names(["Heat.mkv", "heat.JPG"])
    assert plex.for_video("Heat.mkv", False, VIDEO) == "heat.JPG"
    # Two films in one folder: neither is the folder's poster.
    two = Names(["Heat (1995).mkv", "Ronin (1998).mkv", "poster.jpg"])
    assert two.for_video("Heat (1995).mkv", False, VIDEO) is None
    # A film whose name ends in an extra's word is still a film.
    other = Names(["The Other (1972).mkv", "poster.jpg"])
    assert other.for_video("The Other (1972).mkv", False, VIDEO) == "poster.jpg"
    # No video kinds given: only its own picture.
    assert radarr.for_video("Heat (1995).mkv", False) is None


def test_names_are_read_as_they_come():
    odd = Names([None, 5, "", "poster.jpg", b"folder.jpg"])  # type: ignore[list-item]
    assert odd.folder() == "poster.jpg"
    assert odd.for_video("", False, VIDEO) is None
    assert odd.for_video(None, True, VIDEO) is None  # type: ignore[arg-type]
    assert odd.season(-1) is None and odd.season("1") is None  # type: ignore[arg-type]
    assert "POSTER.JPG" in odd and 5 not in odd


def test_a_big_folder_counts_its_films_once():
    """A folder of thousands of loose films: each asks once for its own
    picture, the films counted once for all of them."""
    names = [f"Film {i} (2001).mkv" for i in range(20000)] + ["poster.jpg"]
    many = Names(names)
    for n in names[:200]:
        assert many.for_video(n, False, VIDEO) is None
    assert many._main is not None and len(many._main) == 20000
    assert local_art.FOLDER_PICTURES[0] == "cover"


def test_tmdb_is_asked_once_for_a_poster_the_year_choosing(monkeypatch):
    """Local files' cards ask TMDB's search alone - no details, no credits -
    the year a filter, never part of the words; strict, a hit of another
    year is no poster ("Big Shot (2021)", a show, had shown a film)."""
    from dopeiptv.providers import metadata
    asked = []
    hits = {"tv": [{"id": 1, "name": "The Big Shot", "first_air_date": "2023-05-01",
                    "poster_path": "/film.jpg"}],
            "movie": [{"id": 2, "title": "Heat", "release_date": "1986-01-01",
                       "poster_path": "/old.jpg"},
                      {"id": 3, "title": "Heat", "release_date": "1995-12-15",
                       "poster_path": "/heat.jpg"}]}

    class Resp:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            return None

        def json(self):
            return self.body

    def fake_get(url, params=None, timeout=None, allow_redirects=True):
        assert not allow_redirects
        endpoint = url.rsplit("/", 1)[-1]
        asked.append((endpoint, params.get("query"), params.get("year"),
                      params.get("first_air_date_year")))
        year = params.get("year") or params.get("first_air_date_year")
        rows = hits.get(endpoint, [])
        if year is not None:
            rows = [r for r in rows if str(year) in (r.get("release_date")
                                                     or r.get("first_air_date") or "")]
        return Resp({"results": rows})

    monkeypatch.setattr(metadata.requests, "get", fake_get)
    tm = metadata.TmdbClient("k")
    assert tm.poster_by_search("Heat", "vod", 1995, strict=True) == metadata.TmdbClient.IMG_BASE + "/heat.jpg"
    assert asked == [("movie", "Heat", 1995, None)]
    asked.clear()
    # The year finds nothing; asked again without it, the 2023 film is no
    # poster for a 2021 show.
    assert tm.poster_by_search("Big Shot", "tv", 2021, strict=True) == ""
    assert asked == [("tv", "Big Shot", None, 2021), ("tv", "Big Shot", None, None)]
    # Not strict (no year to go by): the first with a poster, as before.
    assert tm.poster_by_search("Big Shot", "tv").endswith("/film.jpg")
    hits["movie"] = [{"id": 9, "title": "X", "poster_path": "https://evil/x.jpg"}]
    assert tm.poster_by_search("X", "vod") == ""      # only TMDB's own paths
