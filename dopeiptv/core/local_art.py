"""Pictures of a person's own videos that are already on their disk, pure
(#67): what the media managers leave beside them - Kodi's names, which
Sonarr and Radarr write, Plex's, Jellyfin's and Emby's - found by name in a
folder's listing. Nothing is read here: the caller lists a folder once (on
the pool; on a share each listing is a round trip) and hands the names in
(``Names``); what comes back is one of those names, or None.

- A folder's own picture (``Names.folder``): cover, folder, poster, front or
  album (.jpg, .jpeg, .png), the first of them in that order - an album's
  cover as before, a show's or a film's poster.
- A wide picture behind a title's page (``Names.wide``): a film's
  ``<file>-fanart.jpg`` or ``-backdrop.jpg``; a show's folder's, and a
  film's alone in its folder, ``fanart.jpg``, ``backdrop.jpg`` or
  ``background.jpg``.
- A season's folder ("Season 1", "S01", "Staffel 2", "Specials" -
  ``season_number``): its own picture, else in the show's folder Kodi's
  ``season01-poster.jpg`` (``season-specials-poster.jpg`` for Specials),
  ``season1-poster.jpg`` or Plex's ``season01.jpg`` (``Names.season``),
  else the show's own.
- A video (``Names.for_video``): an episode's ``<file>-thumb.jpg`` or Plex's
  ``<file>.jpg``; a film's ``<file>-poster.jpg``, ``<file>.jpg`` or
  ``<file>-thumb.jpg``, and a film alone in its folder - Radarr's "Heat
  (1995)/Heat (1995).mkv" beside its trailer - the folder's picture. An
  episode never takes the folder's: that is its season's or its show's.
- A show's folder (``Names.is_show``): ``tvshow.nfo``, a season's picture,
  a season's folder named so, or two short ones ("S01", "Specials"). TMDB
  is asked about it as a show, never as a film ("Ben 10 (2016)" had shown
  a 2009 film's poster).
- A show's folder for an episode (``show_folder``): the episode's folder,
  or the one above it when that is a season's.
- A video's NFO (``Names.nfo_for``): ``<file>.nfo``, and a film's alone in
  its folder ``movie.nfo``; a show's folder's ``tvshow.nfo``
  (``Names.show_nfo``) - read by core/nfo.py, never here.

Linear in the names; a folder of tens of thousands of files is read once
per listing, its videos counted once (``Names._mains``).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable

#: The picture files the media managers write.
PICTURE_EXTS = (".jpg", ".jpeg", ".png")
#: A folder's own picture, the first found in this order: an album's cover
#: (what was looked for before #67), then a show's or a film's poster.
FOLDER_PICTURES = ("cover", "folder", "poster", "front", "album")
#: A folder's wide picture: Kodi's name, Jellyfin's, Plex's.
WIDE_PICTURES = ("fanart", "backdrop", "background")
#: What a show's folder holds and a film's does not.
SHOW_NFO = "tvshow.nfo"
#: A film's own NFO when it is alone in its folder (core/nfo.py reads it).
MOVIE_NFO = "movie.nfo"

#: "Season 1", "Season 01", "Series 2", "Staffel 3", "Saison 4",
#: "Säsong 5", "Temporada 6"... and Plex's "S01"; anchored, no nesting.
_SEASON = re.compile(
    r"(?i)^(?:season|series|staffel|saison|s[äa]song|s[æa]son|sesong"
    r"|temporada|stagione|seizoen|sezona?|kausi)[ ._-]*0*(\d{1,3})$")
_S_ONLY = re.compile(r"(?i)^s0*(\d{1,3})$")
_SPECIALS = frozenset({"specials", "special"})
#: A season's picture in a show's folder: "season01-poster.jpg",
#: "season-specials-poster.png", Plex's "season01.jpg".
_SEASON_PICTURE = re.compile(
    r"^season(?:\d{1,3}|-specials)(?:-poster)?\.(?:jpe?g|png)$")
#: What a video beside a film is when it is not the film: Plex's, Jellyfin's
#: and Kodi's extras ("Heat (1995)-trailer.mkv"), a release's sample
#: ("sample.mkv", "heat.sample.mkv"). A hyphen before the extras' words:
#: "The Other (1972).mkv" is a film.
_EXTRA = re.compile(
    r"(?:-(?:trailer|sample|featurette|behindthescenes|deleted"
    r"|deletedscene|interview|scene|short|other|extra|clip)\d*$"
    r"|(?:^|[._ ])(?:sample|trailer)$)")


def season_number(name: str) -> int | None:
    """The season a folder is of by its name - "Season 1" 1, "S01" 1,
    "Season 0" and "Specials" 0 - or None for any other folder."""
    if not isinstance(name, str):
        return None
    n = name.strip()
    if n.lower() in _SPECIALS:
        return 0
    m = _SEASON.match(n) or _S_ONLY.match(n)
    return int(m.group(1)) if m else None


def show_folder(episode_path: str) -> str:
    """The folder of *episode_path*'s show: its own folder, or the one
    above when that is a season's ("30 Rock/Season 1/ep.mkv" -> "30 Rock")."""
    folder = os.path.dirname(episode_path)
    if season_number(os.path.basename(folder)) is not None:
        parent = os.path.dirname(folder)
        if parent and parent != folder:
            return parent
    return folder


class Names:
    """The names in one folder, as its listing gave them; asked without
    regard to case, answered with the name as written."""

    def __init__(self, names: Iterable[str]) -> None:
        self._by: dict[str, str] = {}
        for n in names:
            if isinstance(n, str) and n:
                self._by.setdefault(n.lower(), n)
        self._main: list[str] | None = None
        self._main_exts: tuple[str, ...] = ()

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name.lower() in self._by

    def _first(self, stems: Iterable[str]) -> str | None:
        by = self._by
        for stem in stems:
            for ext in PICTURE_EXTS:
                hit = by.get(stem + ext)
                if hit is not None:
                    return hit
        return None

    def folder(self) -> str | None:
        """The folder's own picture."""
        return self._first(FOLDER_PICTURES)

    def season(self, number: int) -> str | None:
        """Season *number*'s picture, asked of its show's folder."""
        if not isinstance(number, int) or number < 0:
            return None
        stems = [f"season{number:02d}-poster", f"season{number}-poster",
                 f"season{number:02d}", f"season{number}"]
        if number == 0:
            stems = ["season-specials-poster", "season-specials"] + stems
        return self._first(stems)

    def is_show(self) -> bool:
        """A show's folder: its nfo, a season's picture, a season's folder
        named so ("Season 1", "Staffel 2"), or two of the shorter ones
        ("S01", "Specials") - one of those alone could be a show's own name
        in a folder of shows."""
        if SHOW_NFO in self._by:
            return True
        short = 0
        for low in self._by:
            if _SEASON_PICTURE.match(low) or _SEASON.match(low):
                return True
            if season_number(low) is not None:
                short += 1
                if short >= 2:
                    return True
        return False

    def is_video_folder(self) -> bool:
        """What a media manager wrote for a show or a film is here: no
        album's folder, whatever music it holds (its theme tune)."""
        return any(n in self._by for n in (SHOW_NFO, "movie.nfo", "season.nfo"))

    def has_video(self, video_exts: tuple[str, ...]) -> bool:
        return any(low.endswith(video_exts) for low in self._by)

    def _mains(self, video_exts: tuple[str, ...]) -> list[str]:
        """The films in the folder by their names' stems - its videos but
        their extras - counted once."""
        if self._main is None or self._main_exts != video_exts:
            stems = []
            for low in self._by:
                if low.endswith(video_exts):
                    stem = os.path.splitext(low)[0]
                    if not _EXTRA.search(stem):
                        stems.append(stem)
            self._main, self._main_exts = stems, video_exts
        return self._main

    def for_video(self, filename: str, episode: bool,
                  video_exts: tuple[str, ...] = ()) -> str | None:
        """*filename*'s own picture beside it; a film alone in the folder
        (among *video_exts*) the folder's picture."""
        if not isinstance(filename, str) or not filename:
            return None
        stem = os.path.splitext(os.path.basename(filename))[0].lower()
        if episode:
            return self._first((f"{stem}-thumb", stem))
        hit = self._first((f"{stem}-poster", stem, f"{stem}-thumb"))
        if hit is not None or not video_exts:
            return hit
        mains = self._mains(tuple(e.lower() for e in video_exts))
        # The film alone in its folder, or an extra beside that one film
        # (its trailer, a sample): the folder's picture is theirs.
        if mains == [stem] or (len(mains) == 1 and _EXTRA.search(stem)):
            return self.folder()
        return None

    def wide(self, filename: str = "", video_exts: tuple[str, ...] = ()) -> str | None:
        """The wide picture of the film *filename*, the folder's own where it
        is alone in it; without one the folder's (a show's)."""
        if not filename:
            return self._first(WIDE_PICTURES)
        stem = os.path.splitext(os.path.basename(filename))[0].lower()
        hit = self._first((f"{stem}-fanart", f"{stem}-backdrop"))
        if hit is None and self._mains(tuple(e.lower() for e in video_exts)) == [stem]:
            hit = self._first(WIDE_PICTURES)
        return hit

    def nfo_for(self, filename: str, episode: bool,
                video_exts: tuple[str, ...] = ()) -> str | None:
        """*filename*'s NFO beside it (``<its name>.nfo``); a film's alone in
        its folder ``movie.nfo`` too - never an extra's, never an episode's
        (core/nfo.py reads it)."""
        if not isinstance(filename, str) or not filename:
            return None
        stem = os.path.splitext(os.path.basename(filename))[0].lower()
        hit = self._by.get(stem + ".nfo")
        if hit is not None or episode or not video_exts or _EXTRA.search(stem):
            return hit
        if self._mains(tuple(e.lower() for e in video_exts)) == [stem]:
            return self._by.get(MOVIE_NFO)
        return None

    def show_nfo(self) -> str | None:
        """The show's NFO in a show's folder, as written."""
        return self._by.get(SHOW_NFO)
