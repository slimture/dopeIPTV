"""A year inside a film's title is the title's own when the film has another
(core/names.film_year): a provider's film is asked of TMDB, told to Trakt and
Simkl and met in Watch together by its right name and year, and what was
looked up by the wrong one is looked up again - never a match the person
picked."""
from __future__ import annotations

import json
import time

import pytest

from dopeiptv.core.names import film_year
from dopeiptv.providers.metadata import PosterResolver

TITLES = [
    ("Blade Runner 2049 (2017)", "Blade Runner 2049", 2017),
    ("EN| 2001: A Space Odyssey (1968) [MULTI] 4K", "2001: A Space Odyssey", 1968),
    ("2001 A Space Odyssey (1968)", "2001 A Space Odyssey", 1968),
    ("Wonder Woman 1984 (2020) x265", "Wonder Woman 1984", 2020),
    ("1917 (2019)", "1917", 2019),
    ("1984 (1984)", "1984", 1984),
    ("SE - 1917", "1917", None),
    ("Blade Runner 2049", "Blade Runner 2049", None),
    # As before: one year, the film's.
    ("Dune 2021 2160p WEB-DL", "Dune", 2021),
    ("Dune 2021 (2021)", "Dune", 2021),
    ("[2021] Dune", "Dune", 2021),
    ("1999 - Fight Club", "Fight Club", 1999),
    ("The Office (2005-2013)", "The Office", 2005),
    ("The Office 2005 - 2013", "The Office", 2005),
]


@pytest.mark.parametrize("raw, title, year", TITLES)
def test_a_providers_title_and_year(raw, title, year):
    assert PosterResolver.clean_title(raw) == (title, year)


def test_a_title_of_nothing_but_years_takes_no_time():
    began = time.monotonic()
    film_year("2001 " * 40_000)
    film_year("(2001) - " * 20_000)
    film_year("2001 -" * 20_000)
    assert time.monotonic() - began < 3


def test_simkl_and_watch_together_have_the_right_film():
    from types import SimpleNamespace

    from dopeiptv.services import together
    from dopeiptv.ui.mw_simkl import _SimklMixin
    film = {"name": "Blade Runner 2049 (2017)"}
    told = _SimklMixin._simkl_payload(SimpleNamespace(tmdb=None), "movie", film)
    assert (told["movie"]["title"], told["movie"]["year"]) == ("Blade Runner 2049", 2017)
    media = together.describe_movie(film)
    assert (media.name, media.title, media.year) == (
        "Blade Runner 2049 (2017)", "Blade Runner 2049", 2017)


def test_what_was_looked_up_by_the_wrong_year_is_looked_up_again(tmp_path):
    pytest.importorskip("PyQt6.QtCore")
    from unittest.mock import MagicMock

    from PyQt6.QtCore import QCoreApplication, QSettings, QThreadPool
    _app = QCoreApplication.instance() or QCoreApplication([])
    s = QSettings(str(tmp_path / "p.ini"), QSettings.Format.IniFormat)
    s.setValue(PosterResolver.CACHE_MATCHER_VER_KEY, 3)
    poster = {"poster_url": "https://tmdb/x.jpg"}
    s.setValue(PosterResolver.CACHE_KEY, json.dumps({
        "vod:blade runner 2049 (2017)": poster,
        "vod:1917 (2019)": {**poster, "manual": True, "tmdb_id": 530915},
        "vod:dune (2021)": poster,
        "vod:heat": poster,
        "vod:nobody knows it": {},
    }))
    r = PosterResolver(QThreadPool(), s, MagicMock())
    assert set(r._cache) == {"vod:1917 (2019)", "vod:dune (2021)", "vod:heat", "vod:nobody knows it"}
    assert r.tmdb_id_for("1917 (2019)", "vod") == 530915
    r._cache["vod:blade runner 2049 (2017)"] = poster
    r._save()
    r.flush()
    again = PosterResolver(QThreadPool(), s, MagicMock())
    assert "vod:blade runner 2049 (2017)" in again._cache       # once alone
