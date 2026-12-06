"""What the player is told of a title as it starts that only its source
knows (_play_open, once the player took the stream).

Where to skip: a media server's marks for a film's or an episode's intro,
recap and credits (providers/mediaserver.marks_of, read from what loading
the title brought - never a request of its own), handed to the player's
"Skip intro" (media/skip_intro.py). A file's chapters the player reads
itself.

Mixed into MainWindow; every step swallows its own errors - nothing here
may keep a stream from playing.
"""
from __future__ import annotations

from typing import Any

from ..core.log import log


class _PlayExtrasMixin:
    def _player_extras(self, url: str, key: Any, kind: str, item: Any) -> None:
        """The player took *url*: what the source says of it besides."""
        p = getattr(self, "player", None)
        if p is None:
            return
        try:
            marks: list = []
            fn = getattr(getattr(self, "client", None), "marks_of", None)
            if kind in ("movie", "episode") and callable(fn) and key is not None:
                marks = list(fn(kind, key) or [])
            if marks:
                p.set_skip_marks(marks)
        except Exception as e:
            log.debug("play extras: the marks to skip not handed over: %s", e)
