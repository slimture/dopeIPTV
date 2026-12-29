"""The last 30 seconds of a live channel saved as a clip - the player's
side.

The options menu's "Save the last 30 seconds", in the picture's group
beside Save a picture, only while a live channel plays from the app's own
rewind buffer and it holds 30 seconds before what is on screen
(core/dvr_clip.held) - never anything else; the window's key for it beside
it. What it is called, where it goes and that it becomes an MP4 are the
window's (ui/mw_player_tools.py), which the player hands the buffer and
the moment (``clip_source``): no connection of its own, nothing told to
the player.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

from ..i18n import tr


class ClipMixin:
    def _clip_init(self) -> None:
        # The window's: the clip saved (None: not offered), its key.
        self.save_clip = None
        self.clip_key = None

    def clip_source(self):
        """(the buffer's store, the moment on screen) when the last
        ``CLIP_S`` seconds can be saved from the app's rewind buffer; else
        None."""
        session = getattr(self, "_dvr", None)
        if session is None or self.current_url is None:
            return None
        from ..core import dvr_clip
        store = getattr(session, "store", None)
        until = self._dvr_wall_now()
        if until is None and store is not None:
            newest = store.newest()
            until = newest.t1 if newest is not None else None
        return (store, until) if dvr_clip.held(store, until) else None

    def _clip_entry(self, menu) -> None:
        """The options menu's entry, with the window's key - only where the
        buffer holds the clip and the window takes it."""
        if self.save_clip is None or self.clip_source() is None:
            return
        key = self.clip_key() if callable(self.clip_key) else ""
        act = menu.addAction(tr("clip_save") + (f"\t{key}" if key else ""))
        act.triggered.connect(lambda _c=False: self.save_clip())
