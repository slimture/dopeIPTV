"""A picture of what plays, saved - the player's side.

The options menu's "Save a picture", in the picture's group, only while
something with a picture plays (never sound alone, a station, cover art);
the window's key for it shown beside it. The window decides where it goes
and what it is called (core/snapshot.py, ui/mw_player_tools.py) and hands
the path back to ``take_picture``: the player writes the frame as decoded - no
subtitles, no overlays (screenshot-to-file's "video") - off the window's
thread (a 4K PNG takes a moment), and ``picture_taken`` says how it went.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

from ..core import stream_info
from ..core.log import log
from ..i18n import tr


class SnapshotMixin:
    def _snapshot_init(self) -> None:
        # The window's: the picture saved, where it decides (None: not
        # offered), and its key for the menu ("" for none).
        self.save_picture = None
        self.picture_key = None

    def picture_offered(self) -> bool:
        """Whether what plays has a picture to save: a stream with a real
        video track - never sound alone (a station, music with cover art)."""
        m = self.video.mpv
        if m is None or self.current_url is None or self.audio_only():
            return False
        try:
            tracks = m.track_list
        except Exception:
            return False
        return stream_info.has_picture(tracks)

    def take_picture(self, path: str) -> bool:
        """The player saves the frame on screen to *path* (its extension says the
        kind, PNG), the video alone; ``picture_taken`` (path, saved) says
        how it went, from the player's thread. False when it could not be asked."""
        m = self.video.mpv
        if m is None or self.current_url is None:
            return False
        run = getattr(m, "command_async", None)
        try:
            if not callable(run):
                m.command("screenshot-to-file", path, "video")
                self.picture_taken.emit(path, True)
                return True
            done = run("screenshot-to-file", path, "video")
        except Exception as e:
            log.warning("picture not saved: %s", e)
            return False

        def told(fut) -> None:           # the player's thread, or this one if done already
            try:
                ok = fut.exception() is None
            except Exception:
                ok = False
            self.picture_taken.emit(path, ok)
        done.add_done_callback(told)
        return True

    def _picture_entry(self, menu) -> None:
        """The options menu's entry, with the window's key - only where a
        picture can be saved and the window takes it."""
        if self.save_picture is None or not self.picture_offered():
            return
        key = self.picture_key() if callable(self.picture_key) else ""
        act = menu.addAction(tr("snap_save") + (f"\t{key}" if key else ""))
        act.triggered.connect(lambda _c=False: self.save_picture())
