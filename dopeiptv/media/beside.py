"""The subtitle files beside a video of this computer's, among its tracks.

A film played from a folder with "Film.srt" or "Film.sv.srt" beside it (core/
subtitle_files.py says which files those are) has them in the Subtitles menu
without being asked. One of the same film named otherwise is there too, after
them, and shows only when picked. They are looked for on a thread of their own, so a slow
network folder never holds the picture, and given to the player once the
file's own tracks are known, which keep their numbers. Which one shows is the
subtitle setting's to say (tracks._apply_sub_rule, which waits for them a
moment: ``awaited``); nothing is filed under the title for being found.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..core import library, privacy
from ..core.log import log

if TYPE_CHECKING:
    from ..core import subtitle_files       # loaded with the first video file

#: How long the subtitle setting waits for them before it goes by what there is.
WAIT_S = 3.0
MOST = 30


@dataclass(frozen=True)
class _File:
    path: str           # the file, or its copy without stray marks
    lang: str
    title: str
    plain: bool         # named as the video alone: no language, no kind
    default: bool
    forced: bool        # marked so: signs and foreign speech alone
    akin: bool = False  # the same film's, named otherwise: for the person to pick


def is_here(url: str | None) -> bool:
    """Whether *url* is a file of this computer's (or a network drive's)."""
    return bool(url) and "://" not in str(url) and os.path.isabs(str(url))


def for_play(url: str, have: list[str]) -> Beside | None:
    """The search for *url*, None for what is no video file here; *have*
    the title's own subtitle files, which are not added twice."""
    return Beside(url, have) if is_here(url) and url.lower().endswith(library.VIDEO_EXTS) else None


def _same(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _title(f: subtitle_files.Found) -> str:
    from ..core import subtitle_files
    w = f.words
    if not w.lang:
        return os.path.basename(f.path)
    name = " ".join(x for x in (w.title or subtitle_files.name_of(w.lang), "SDH" if w.sdh else "",
                                "forced" if w.forced else "") if x)
    return name or os.path.basename(f.path)


class Beside:
    """One play's: looked for from the start, added once."""

    def __init__(self, url: str, have: list[str]) -> None:
        self.url = url
        self._have = {_same(p) for p in have}
        self._files: list[_File] = []
        self._looked = threading.Event()
        self._added: list[_File] | None = None
        self._until = time.monotonic() + WAIT_S
        # As it began: on a slow folder the look is still going on when a
        # private film was stopped and private viewing ended.
        self._private = privacy.playing_private()
        self._over = False
        threading.Thread(target=self._look, name="subtitles-beside", daemon=True).start()

    def over(self) -> None:
        """What plays was stopped, or is another: a look still going on
        adds, writes and logs nothing."""
        self._over = True

    def _unsaid(self) -> bool:
        return self._over or self._private or privacy.playing_private()

    def _look(self) -> None:
        from ..core import subtitle_files
        from .tracks import _holds_subtitles, _subtitle_to_load
        try:
            for f in subtitle_files.beside(self.url)[:MOST]:
                if self._over:
                    return
                if _same(f.path) in self._have or not _holds_subtitles(f.path):
                    continue
                w = f.words
                self._files.append(_File(_subtitle_to_load(f.path, self._unsaid), w.lang, _title(f),
                                         not (w.lang or w.forced or w.sdh), w.default, w.forced))
            for f in subtitle_files.akin(self.url)[:MOST - len(self._files)]:
                if self._over:
                    return
                if _same(f.path) not in self._have and _holds_subtitles(f.path):
                    # By its whole name, which says which cut it is of.
                    self._files.append(_File(_subtitle_to_load(f.path, self._unsaid), f.words.lang,
                                             os.path.basename(f.path), False, False, f.words.forced, True))
        except Exception as e:
            if not self._over:
                log.debug("subtitles beside the file not looked for: %s", type(e).__name__)
        finally:
            self._looked.set()

    def poll(self, m: Any) -> None:
        """(the window's thread) Given to the player once both are ready."""
        if self._over or self._added is not None or not self._looked.is_set():
            return
        if self._files and not (m.track_list or []):
            return                          # the file's own tracks first
        added = []
        for f in self._files:
            try:
                m.command("sub-add", f.path, "cached", f.title, f.lang)
                added.append(f)
            except Exception as e:
                if not added and time.monotonic() < self._until:
                    return                  # the player is between two files
                log.info("a subtitle beside the file was not added: %s", type(e).__name__)
        self._added = added
        if self._added:
            log.info("subtitles: %d beside the file", len(self._added))
            self._until = time.monotonic() + WAIT_S

    def awaited(self, tracks: list[dict]) -> bool:
        """Whether the subtitle setting should wait for them still."""
        if time.monotonic() >= self._until:
            return False
        if self._added is None:
            return True
        there = {t.get("external-filename") for t in tracks}
        return any(f.path not in there for f in self._added)

    def choosable(self, subs: list[dict]) -> list[dict]:
        """*subs* without those of the same film named otherwise, which may be
        of another cut: only the person picks one."""
        paths = {f.path for f in self._added or () if f.akin}
        return [t for t in subs if t.get("external-filename") not in paths] if paths else subs

    def forced(self, track: dict) -> bool:
        """Whether *track* is a file beside the video whose name says forced."""
        path = track.get("external-filename")
        return bool(path) and any(f.forced and f.path == path for f in self._added or ())

    def best(self, subs: list[dict]) -> dict | None:
        """The one "On" shows where none is in a language asked for: the one
        whose name says default, else the one named as the video alone."""
        for want in (lambda f: f.default, lambda f: f.plain):
            paths = {f.path for f in self._added or () if want(f)}
            hit = next((t for t in subs if t.get("external-filename") in paths), None)
            if hit is not None:
                return hit
        return None
