"""The player's tools in the window: what its keys do, and what the window
knows that the player does not.

Playback speed (media/speed.py): the keys one step slower, faster and back
to normal - only where a speed is offered (never a live channel), said in
the picture's corner as it changes; Watch together's room keeps everyone
at normal speed, so while one is open the speed is locked (``speed_lock``,
the menu's entry greyed saying why, the keys saying it) and entering one
puts what plays back to normal speed (mw_together). TV mode's Options has
a Speed tile of its own, there only where a speed is offered.

A picture of what plays (media/snapshot.py): the options menu's entry and
its key, only while something with a picture plays. Saved as a PNG in the
app's own folder in the pictures folder (core/snapshot.py: named by the
title and the time, never over another), said in the picture's corner and
in a message with Open folder. While what plays is private it is asked
first, as a recording is, and then named without its title; nothing of the
title goes to the log.

A title's chapters (media/chapters.py): the keys to the next and the
previous one where it has some, the chapter gone to said in the picture's
corner.

Nerd's frame stepping (media/ab_loop.py): its keys one frame back and
forward while paused, for what can be sought.

The sound output (media/sound_output.py): a device chosen that is not
there now gives way to the system's default - said once, in the picture's
corner while something plays, else in a note.

Mixed into MainWindow; thin dispatch into self.player.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import QStandardPaths
from PyQt6.QtGui import QKeySequence

from ..core import play_speed, privacy, snapshot
from ..core.log import log
from ..core.xdg import open_folder
from ..i18n import tr

#: How long the speed chosen by a key is said in the picture's corner (ms).
SAY_MS = 1200
#: The rebindable actions of the player's tools: in the command palette only
#: where they apply (_player_tool_applies).
TOOL_ACTIONS = frozenset({"speed_slower", "speed_faster", "speed_normal", "snapshot",
                          "chapter_prev", "chapter_next", "frame_back", "frame_next"})
#: How long "Picture saved" is said in the picture's corner (ms).
SAVED_MS = 1500


class _PlayerToolsMixin:
    def _player_tools_wire(self, p) -> None:
        """The player told what only the window knows (mw_build_detail)."""
        p.speed_lock = self._speed_lock_reason
        p.save_picture = self._save_picture
        p.picture_key = lambda: self._tool_key_text("snapshot")
        p.picture_taken.connect(self._picture_taken)
        p.sound_device_gone.connect(self._sound_device_gone)

    def _tool_key_text(self, sid: str) -> str:
        """The key in force for *sid* as this system writes it, for the
        player's menu ("" for none)."""
        seq = self.shortcut_sequence(sid)
        return QKeySequence(seq).toString(QKeySequence.SequenceFormat.NativeText) if seq else ""

    def _player_tool_applies(self, sid: str) -> bool:
        """Whether the player's tool *sid* (TOOL_ACTIONS) does something for
        what plays now - the command palette lists it only then."""
        if not self._player_up():
            return False
        p = self.player
        if sid.startswith("speed_"):
            return bool(p.speed_offered() and not p.speed_locked())
        if sid == "snapshot":
            return bool(p.picture_offered())
        if sid in ("chapter_prev", "chapter_next"):
            return bool(p.chapter_list())
        if sid in ("frame_back", "frame_next"):
            return bool(p.ab_offered() and getattr(p, "_paused", False))
        return False

    # -- playback speed --------------------------------------------------------------

    def _speed_lock_reason(self) -> str:
        """Why the speed cannot be changed now: a room of Watch together keeps
        everyone in step."""
        return tr("speed_together") if getattr(self, "_together_room", None) is not None else ""

    def _shortcut_speed(self, direction: int) -> None:
        """A speed key: one step slower (< 0), faster (> 0) or normal (0) -
        for what has a length alone; said in the picture's corner."""
        if self._typing() or not self._player_up():
            return
        p = self.player
        if not p.speed_offered():
            return
        why = p.speed_locked()
        if why and direction != 0:
            p.show_number_entry(why, 3000)
            return
        got = p.speed_step(direction)
        if got is not None:
            words = tr("sc_speed_normal") if got == play_speed.NORMAL else p.speed_label(got)
            p.show_number_entry(words, SAY_MS)

    def _tv_speed_tile(self) -> tuple[bool, str, bool]:
        """TV mode's Speed tile: (shown, the words under it, may be pressed) -
        shown only where a speed is offered."""
        p = getattr(self, "player", None)
        if p is None or not p.speed_offered():
            return False, "", False
        why = p.speed_locked()
        if why:
            return True, why, False
        now = p.speed()
        return True, tr("opt_speed_normal") if now == play_speed.NORMAL else p.speed_label(now), True

    def _tv_speed_next(self) -> None:
        """OK on the tile: the next speed round the list."""
        p = getattr(self, "player", None)
        if p is not None and p.speed_offered() and not p.speed_locked():
            p.set_speed(play_speed.cycle(p.speed()))

    def _shortcut_speed_slower(self) -> None:
        self._shortcut_speed(-1)

    def _shortcut_speed_faster(self) -> None:
        self._shortcut_speed(1)

    def _shortcut_speed_normal(self) -> None:
        self._shortcut_speed(0)

    # -- a picture of what plays ------------------------------------------------------

    def _shortcut_snapshot(self) -> None:
        if self._typing() or not self._player_up():
            return
        if self.player.picture_offered():
            self._save_picture()

    def _picture_private_ok(self) -> bool:
        """Watching privately (core/privacy): the picture is a file that
        stays after private viewing ends - asked first, Cancel the default,
        as a recording is (mw_recording._rec_private_ok)."""
        idx = self._choice_dialog(
            tr("snap_private_title"), tr("snap_private_body"),
            [(tr("snap_private_go"), "normal"), (tr("common_cancel"), "primary")])
        log.info("picture: %s while watching privately",
                 "asked and saved" if idx == 0 else "not saved")
        return idx == 0

    def _picture_folder(self) -> str:
        known = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        return snapshot.folder(known=known or "")

    def _save_picture(self) -> None:
        """The menu's entry and the key: the frame on screen saved, where
        core/snapshot.py says; said once mpv has written it."""
        p = getattr(self, "player", None)
        if p is None or not p.picture_offered():
            return
        private = privacy.playing_private()
        if private and not self._picture_private_ok():
            return
        where = self._picture_folder()
        path = None
        if snapshot.ensure_folder(where):
            title = "" if private else p.title_lbl.text()
            path = snapshot.reserve(where, snapshot.file_name(title, private=private))
        if path is None:
            log.warning("picture: no file could be made in the pictures folder")
            self._picture_failed()
            return
        if not p.take_picture(path):
            snapshot.drop(path)
            self._picture_failed()

    def _picture_taken(self, path: str, ok: bool) -> None:
        """mpv has written the picture (*ok*) or not: said in the picture's
        corner, and a message with Open folder."""
        if not ok:
            snapshot.drop(path)
            log.warning("picture: mpv did not save it")
            self._picture_failed()
            return
        folder = os.path.dirname(path)
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        log.info("picture saved (%d KB)", size // 1024)
        p = getattr(self, "player", None)
        if p is not None and p.current_url:
            p.show_number_entry(tr("snap_saved"), SAVED_MS)
        shown = os.path.join(os.path.basename(os.path.dirname(folder)), os.path.basename(folder))
        self._show_action_toast(tr("snap_saved_in", folder=shown), 0,
                                lambda: open_folder(folder), label=tr("btn_open_folder"),
                                key="snapshot")

    def _picture_failed(self) -> None:
        p = getattr(self, "player", None)
        if p is not None and p.current_url:
            p.show_number_entry(tr("snap_failed"), 3000)
        else:
            self._flash_status(tr("snap_failed"))

    # -- the sound output --------------------------------------------------------------

    def _sound_device_gone(self) -> None:
        p = getattr(self, "player", None)
        if p is not None and p.isVisible() and p.current_url:
            p.show_number_entry(tr("sound_device_gone"), 5000)
        else:
            self._flash_status(tr("sound_device_gone"))

    # -- Nerd: one frame at a time ------------------------------------------------------

    def _shortcut_frame_back(self) -> None:
        if not self._typing() and self._player_up():
            self.player.frame_step(back=True)

    def _shortcut_frame_next(self) -> None:
        if not self._typing() and self._player_up():
            self.player.frame_step(back=False)

    # -- chapters ------------------------------------------------------------------------

    def _shortcut_chapter(self, direction: int) -> None:
        if self._typing() or not self._player_up():
            return
        p = self.player
        ch = p.chapter_step(direction)
        if ch is not None:
            p.show_number_entry(p.chapter_label(ch), SAY_MS)

    def _shortcut_chapter_prev(self) -> None:
        self._shortcut_chapter(-1)

    def _shortcut_chapter_next(self) -> None:
        self._shortcut_chapter(1)
