"""Multiview: watch up to four live channels at once in a 2x2 grid.

A separate top-level window holding four lightweight video cells, each its own
video surface (`_MpvGLWidget`) - the *docked* embedded player is never
touched. Click a cell to give it audio focus (the others stay muted); right-
click for mute, swap/move, and remove. Channels are added from the main list's
right-click "Add to multiview", capturing whatever playlist is active at that
moment - so four cells can come from four different accounts, sidestepping a
single account's connection limit.

The window mirrors the pop-out player's chrome options: title-bar-less by
default (drag a cell to move it), with right-click "Always on top" and
"Show title bar". Cell titles/numbers auto-hide and reappear on mouse
movement; a seek bar shows position/pause for seekable (timeshift/catch-up)
cells. Space pauses the focused cell; Left/Right seek it.

Layouts beside the grids: one big cell and three or five small ones
(core/mv_layout.py), a small cell dragged onto the big one or moved there
from its menu. Saved sets (``_mv_sets_menu``, in a cell's menu): "Save this
set…" keeps the layout and each cell's channel by its source and stream id
- never while watching privately -, a set's name opens the grid in its
layout with those channels again, looked up among what the lists show
(hidden, locked, a kids profile's); a cell of another source than the one
in use is left out and said; over the account's connection limit, or
with none known, it asks once for the whole set (``_conn_ok_set``), not once
per cell. The sets are a profile's own setting
(``mv_layout.SETS_KEY``), synced as the other multiview settings are.

Heads-up for the user: each cell is a separate stream = a separate connection
to the provider. On a low connection-limit account the extra cells will be
refused (the same 458 / "all connections in use" the diagnosis reports).

Kept out of main_window.py to keep that file lean.
"""
from __future__ import annotations

import time
from functools import partial

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMenu

from ..core import connections, mv_layout, offline, privacy
from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from ..media import players
from . import message_box
# The cell and the grid's window live in modules of their own; both stay
# importable from here.
from .multiview_cell import _MultiviewCell, _as_int  # noqa: F401
from .multiview_window import _MultiviewWindow
from .widgets import popup_menu_over_video, submenu


#: How soon after its menu closed a Multiview entry chosen there is read as
#: chosen from it (s): Qt's own menus trigger it at once, a desktop's global
#: menu a moment later.
MENU_GRACE_S = 1.0
#: And at most this long after the menu opened, whatever it says - a
#: desktop's global menu may never say it closed (s).
MENU_OPEN_S = 30.0
#: A press again this soon after one that only brought the grid forward,
#: and the grid still behind: the desktop ignored it - shown anew, then the
#: old way (s).
RETRY_S = 5.0


class _MultiviewMixin:
    """MainWindow mixin: the multiview grid of independent live streams."""
    def _add_channel_to_multiview(self, it, cell: int | None = None) -> None:
        """Build the live stream URL for a channel item (using the currently
        active playlist's client) and drop it into multiview cell *cell*
        (0..3), or the first free cell when None."""
        sid = it.get("stream_id")
        if sid is None:
            return
        if not getattr(self, "_kids_allows", lambda _it, _m="live": True)(it, "live"):
            return          # a kids profile: nothing for adults (mw_profiles)
        if not self._lock_may("live", it, self._item_key(it)):
            return
        fmt = self.settings.value("stream_format", "ts")

        def address():
            # A box that transcodes says which address (ui/mw_box.py).
            play = getattr(self, "_live_play_url", None)
            return (play(sid, fmt, "multiview") if play is not None
                    else self.client.live_url(sid, fmt))
        # A media server opens the channel to give its address, a portal
        # asks create_link: off the window's thread first, as the player's.
        later = getattr(self, "_links_later", None)
        came = partial(self._mv_address_came, it, cell, getattr(self, "_multiview_win", None))
        if later is not None and later(address, came, key=f"multiview-{sid}-{cell}"):
            return
        try:
            url = address()
        except Exception:
            url = it.get("_url")
        # Watching in multiview counts as watching - record it in History
        # just like docked playback does.
        try:
            self.history.add(
                url, it.get("name") or it.get("title") or "",
                it.get("stream_icon"), self._item_key(it), "live",
                extra={"stream_id": sid, "num": it.get("num"),
                       "tv_archive": it.get("tv_archive"),
                       "tv_archive_duration": it.get("tv_archive_duration")})
        except Exception:
            pass   # hosts without a history store (tests) just skip it
        self.add_to_multiview(
            url, it.get("name") or it.get("title") or "", cell,
            item=it, client=self.client, guide=getattr(self, "xmltv", None),
            playlist=self._active_playlist_name(), source=self._mv_source(), live=True)

    def _mv_address_came(self, it, cell: int | None, win) -> None:
        """The address a cell waited for is in: added - unless the grid it
        was asked for in has been closed meanwhile."""
        if win is not None and getattr(self, "_multiview_win", None) is not win:
            return
        self._add_channel_to_multiview(it, cell)

    def _multiview_available(self) -> bool:
        """Multiview is made of OpenGL video surfaces, and on a display with
        no OpenGL, building one aborts the process. Say so instead of opening
        the grid. (Without the player the cells just stay blank, as before.)"""
        if players.opengl_available():
            return True
        try:
            self._show_toast(tr("video_no_gl"), 5000)
        except Exception:
            pass
        return False

    def _multiview_cell_count(self) -> int:
        """How many cells the grid has, or will have when it opens - so an
        "Add to multiview" menu offers each of them, not a fixed four."""
        mvw = getattr(self, "_multiview_win", None)
        if mvw is not None:
            return len(mvw.cells)
        return mv_layout.count(self.settings.value("mv_cells", 4))

    def _mv_source(self, docked: bool = False) -> str:
        """The source (id) a cell's stream is from: the active one's, or -
        *docked* - the one the docked player plays from."""
        find = getattr(self, "_conn_player_source" if docked else "_conn_source", None)
        return find() if find is not None else ""

    def _active_playlist_name(self) -> str:
        store = getattr(self, "playlist_store", None)
        pl = store.active() if store else None
        return (pl or {}).get("name") or ""

    def _ensure_multiview_window(self, layout: str | None = None):
        """Create the multiview window if needed - in *layout* (a saved set's)
        or Settings' -, then bring it to the front.
        raise_ + activateWindow is the reliable cross-platform way back to it -
        on macOS separate app windows don't cycle with Cmd+Tab."""
        self._maybe_show_multiview_info()
        if self._multiview_win is None:
            self._multiview_win = _MultiviewWindow(self, layout)
            geo = (self.settings.value("mv_geometry")
                   if self.settings.value("mv_remember_geo", "true") == "true"
                   else None)
            if not (geo is not None
                    and self._multiview_win.restoreGeometry(geo)):
                self._multiview_win.resize(960, 560)
        w = self._multiview_win
        w.show()
        w.raise_()
        w.activateWindow()
        return w

    def _show_multiview(self) -> None:
        """The Multiview entry (the View menu's, the command palette's):
        opens multiview; open but behind the app - another window in front,
        or minimised - it is brought forward (raised and activated, nothing
        closed: a grid left behind the main window had no way back); only
        when it already is the window in front does it close it. A grid
        that is playing asks first, so one stray click cannot drop every
        connection - kept, it is brought forward."""
        if not self._multiview_available():
            return
        w = self._multiview_win
        if w is None or not w.isVisible():
            self._ensure_multiview_window()
            return
        if w.isMinimized():
            w.showNormal()
            self._ensure_multiview_window()
            return
        if not self._mv_in_front(w) and self._mv_bring_forward(w):
            return
        self._mv_tries = None
        if any(c.url for c in w.cells) and not self._confirm_close_multiview():
            self._ensure_multiview_window()
            return
        self._close_multiview(hand_back=True)

    def _mv_bring_forward(self, w) -> bool:
        """The grid behind the app brought forward - True; False when two
        presses in a row could not (the desktop ignores a request to raise a
        window: GNOME on Wayland can), so the entry takes the old way and
        the grid can always be closed. The first press raises it; one again
        within ``RETRY_S`` with the grid still behind shows it anew (hidden
        and shown: a newly mapped window comes on top); a third, the old
        way."""
        now = time.monotonic()
        tries = getattr(self, "_mv_tries", None)
        step = tries[0] if tries is not None and now - tries[1] <= RETRY_S else 0
        left = getattr(w, "left_at", None)
        if step and left is not None and left > tries[1]:
            step = 0            # it came forward since, and was left: no desktop's refusal
        if step == 0:
            self._ensure_multiview_window()
            self._mv_tries = (1, now)
            return True
        if step == 1:
            log.info("multiview: the grid did not come forward - shown anew")
            w.remap()
            self._ensure_multiview_window()
            self._mv_tries = (2, now)
            return True
        log.info("multiview: the grid still did not come forward - the entry closes it")
        self._mv_tries = None
        return False

    def _mv_menu_shown(self) -> None:
        """The View menu opens: whether the grid was the window in front as
        it did - the click on the main window's menu bar takes the
        activation from it before the entry is chosen - and when."""
        w = getattr(self, "_multiview_win", None)
        self._mv_front_at_menu = (bool(w is not None and w.in_front()), time.monotonic())
        self._mv_menu_closed_at = None

    def _mv_menu_hidden(self) -> None:
        self._mv_menu_closed_at = time.monotonic()

    def _mv_view_triggered(self, action) -> None:
        """Another of the View menu's entries chosen: what the menu saw of
        the grid is not the Multiview entry's to read any more."""
        if action is not (getattr(self, "_menu_actions", None) or {}).get("multiview"):
            self._mv_front_at_menu = None

    def _mv_in_front(self, w) -> bool:
        """Whether the grid is the window in front now, or was as the menu
        the entry was chosen from opened - that menu just closed (within
        ``MENU_GRACE_S``), or is still up and opened within ``MENU_OPEN_S``
        (a global menu may never say it closed) - read once."""
        seen = getattr(self, "_mv_front_at_menu", None)
        closed = getattr(self, "_mv_menu_closed_at", None)
        self._mv_front_at_menu = None
        if w.in_front():
            return True
        if not seen or not seen[0]:
            return False
        now = time.monotonic()
        if now - seen[1] > MENU_OPEN_S:
            return False
        return closed is None or now - closed <= MENU_GRACE_S

    def _confirm_close_multiview(self) -> bool:
        # Close the default (Enter), Keep for Escape and the window's close.
        return message_box.choose(
            self, tr("mv_toggle_title"), tr("mv_toggle_body"),
            [(tr("mv_keep"), message_box.NORMAL), (tr("mv_close"), message_box.PRIMARY)],
            default=1, escape=0) == 1

    def _docked_context_menu(self, global_pos) -> None:
        """Right-click on the docked video: Pause, Stop and full screen, then
        the options button's whole menu (populate_options_menu: the sound,
        subtitles and text, the picture, watching elsewhere - multiview
        among it -, the sleep timer, the technical, Settings)."""
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None):
            return
        menu = QMenu(self)
        paused = getattr(p, "_paused", False)
        menu.addAction(tr("btn_play") if paused else tr("btn_pause"),
                       p.toggle_pause)
        # The Stop button: it also ends the recording, the scrobbles and the
        # wake lock (player.stop() alone left the screen kept awake).
        menu.addAction(tr("btn_stop"), p.stop_btn.click)
        # In fullscreen the same toggle leaves it, so label it accordingly.
        menu.addAction(
            tr("tooltip_exit_fullscreen") if getattr(p, "_fs_ui", False)
            else tr("tooltip_fullscreen"),
            lambda: p.double_clicked.emit())
        menu.addSeparator()
        # The options button's menu, whole: multiview, casting and Watch
        # together are in it, with the other ways to watch elsewhere.
        p.populate_options_menu(menu)
        popup_menu_over_video(menu, global_pos)

    def _send_docked_to_multiview(self) -> None:
        # A cell can take a file, but cannot follow a local channel's clock.
        if (getattr(self, "_last_playback", None) or {}).get("kind") == "virtual":
            return
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None):
            return
        url = p.current_url
        it = getattr(self, "_playing_item", None)
        title = ((it or {}).get("name") or (it or {}).get("title")
                 or getattr(self, "_base_title", "") or "")
        # Hand the playhead over with the stream: a film or episode moved to a
        # cell continues where you were watching instead of starting again.
        # Read BEFORE add_to_multiview, which may stop the docked player to
        # free the provider connection. Only finite content has a meaningful
        # position - live has no duration and belongs at the live edge.
        start = 0.0
        try:
            if p.playback_duration() > 1:
                start = p.playback_position()
        except Exception:
            start = 0.0
        # A web page's sound apart and headers go with its picture.
        web_file = getattr(p, "_web_file", None)
        web_file = web_file if web_file and (web_file[0] or web_file[1]) else None
        # A web page, or an address opened from outside the source's lists,
        # is no source's in the cell either: never its headers, proxy or
        # route, a web page never through the bridge (the player's own rule).
        alone = "web" if getattr(p, "_play_web", False) else \
            "outside" if getattr(p, "_play_outside", False) else ""
        self._mv_note_docked(url, title)
        self.add_to_multiview(url, title, item=it,
                              client=getattr(self, "client", None),
                              guide=getattr(self, "xmltv", None),
                              playlist=self._active_playlist_name(),
                              start=start, source=self._mv_source(docked=True),
                              web_file=web_file, alone=alone,
                              live=(getattr(self, "_last_playback", None) or {}).get("kind")
                              == "live" and not getattr(self, "_playing_catchup", False))

    #: How many of the window's titles sent to cells are remembered at most.
    MV_DOCKED_MAX = 16

    def _mv_note_docked(self, url: str, title: str) -> None:
        """What the window played as it went to a cell, for the hand back:
        a film, an episode, a recording or a file goes on in the window as
        that very title - its key, its series and what plays on after it,
        its resume point and History - not as a nameless film. A cell is
        handed nothing of it (_playing_item is a live channel's alone), so
        it is kept here by the address the cell plays, until multiview
        closes. A live channel needs none: it zaps by its own row."""
        lp = getattr(self, "_last_playback", None) or {}
        kind = str(lp.get("kind") or "")
        if not kind or kind == "live" or lp.get("key") is None:
            return
        sent = getattr(self, "_mv_docked", None)
        if not isinstance(sent, dict):
            sent = self._mv_docked = {}
        sent.pop(url, None)
        sent[url] = {"kind": kind, "key": lp.get("key"),
                     "title": lp.get("title") or title, "icon": lp.get("icon_url"),
                     "item": lp.get("item"), "series_ctx": lp.get("series_ctx"),
                     "ep_queue": list(lp.get("ep_queue") or []),
                     "ep_index": lp.get("ep_index", -1),
                     "web_file": getattr(getattr(self, "player", None), "_web_file", None)}
        pick = getattr(self, "_web_pick", None)
        if kind == "web" and isinstance(pick, dict) and pick.get("url") == url:
            sent[url]["web_live"] = bool(pick.get("live"))
        while len(sent) > self.MV_DOCKED_MAX:
            sent.pop(next(iter(sent)))

    def add_to_multiview(self, url: str, title: str,
                         cell: int | None = None, item: dict | None = None,
                         client=None, guide=None, playlist: str = "",
                         start: float = 0.0, source: str = "",
                         web_file: tuple[str, dict[str, str]] | None = None,
                         alone: str = "", live: bool = False) -> None:
        if not url or not self._multiview_available():
            return
        # What the playlist said of the channel (mw_stream_extras): a DRM
        # nothing here opens said and nothing opened; a ClearKey key
        # server's keys asked first - the docked player left as it is.
        gate = getattr(self, "_extras_gate", None)
        if gate is not None and gate(url, title, partial(
                self.add_to_multiview, url, title, cell, item=item, client=client,
                guide=guide, playlist=playlist, start=start, source=source,
                web_file=web_file, alone=alone, live=live), look=False):
            return
        # Nerd's VPN guard, said as the docked player says it - before the
        # docked player lets its stream go for a cell that would stay black.
        guard = getattr(self, "_vpn_guard_blocks", None)
        if guard is not None and guard(url):
            return
        # One more connection to the account: said first when the account
        # does not allow it (core/connections.py), and only then.
        ok = getattr(self, "_conn_ok_multiview", None)
        if ok is not None and not ok(cell, url, source):
            return
        # Free the docked player's connection: otherwise a single-connection
        # account refuses the multiview cell (the same channel then only plays
        # docked), and you'd have two streams and two audio tracks at once.
        # Optional (Settings): an account with spare connections can keep the
        # docked player running instead.
        if self.settings.value("mv_stop_docked", "true") == "true":
            if not self._mv_recording_may_end(url, title):
                return
            self._stop_docked_for_multiview()
        self._ensure_multiview_window().add_stream(
            url, title, cell, item=item, client=client, guide=guide,
            playlist=playlist, start=start, source=source, web_file=web_file, alone=alone,
            live=live, relink=client is getattr(self, "client", None)
            and source == self._mv_source())
        # Watching only multiview is watching video too: without this the
        # screensaver came on mid-match (the docked player had let go).
        self.wake.acquire(f"Multiview: {title}")

    # -- a cell's live channel opened again (ui/multiview_reconnect.py) -------

    def _mv_auto_reconnect(self) -> bool:
        """Settings > Playback's automatic reconnect of live channels: the
        cells' too."""
        return self.settings.value("auto_reconnect_live", "true") == "true"

    def _mv_may_reopen(self, cell) -> bool:
        """May *cell* open its dropped channel again now? Not while offline
        mode refuses it, nor while its account has no room: nothing asked,
        it only waits. Another cell that waits itself holds nothing. With no
        limit known the cells the person put side by side may stay so, but
        anything else on the account - the player, a recording, a cast - is
        waited for."""
        url = getattr(cell, "_live_url", None) or ""
        if not url or offline.stream_refusal(url):
            return False
        if not connections.is_network(url) or not hasattr(self, "_conn_uses"):
            return True
        source = str(cell.source_id or self._conn_source())
        try:
            uses = [u for u in self._conn_uses() if u.kind != "multiview"]
            waiting = getattr(self, "_dl_player_waiting", None)   # its own reconnect
            uses += waiting() if callable(waiting) else []
            rest = len(uses)
            for c in getattr(self._multiview_win, "cells", None) or []:
                if c is not cell and not c._again.waiting and not c._again.held \
                        and connections.is_network(c.url):
                    uses.append(connections.Use("multiview", str(c.source_id or ""), str(c.url)))
            listed, key = self._conn_by_account(uses, source)
            served = self._conn_served(source)
            cap = self._conn_cap(key)
            if cap:
                full = connections.own_count(listed, key) + served + 1 > cap
            else:
                full = connections.own_count(listed[:rest], key) + served > 0
            if full or self._tuner_verdict(url, uses) is not None:
                log.debug("multiview: cell %s waits for room on the account", cell.number)
                return False
            self._conn_server_room(uses, source)
            return True
        except Exception as e:      # not known: it waits, as a full account
            log.debug("multiview: the account's connections not counted: %s", e)
            return False

    def _mv_fresh_address(self, cell, came) -> bool:
        """A new address for *cell*'s channel where the old one may be good
        once (a portal's link, a media server's): asked off the window's
        thread, *came* told it, "" for none. False: the old one does."""
        client, sid = cell._client, (cell._item or {}).get("stream_id")
        if not getattr(cell, "relink", False) or sid is None \
                or not getattr(client, "slow_links", False):
            return False
        fmt = self.settings.value("stream_format", "ts")

        def work() -> str:
            forget = getattr(client, "forget_link", None)
            if callable(forget):
                forget(sid)
            play = getattr(client, "play_url", None)
            return str((play(sid, "multiview") if callable(play)
                        else client.live_url(sid, fmt)) or "")

        run_async(self.pool, work, came, lambda _e=None: came(""))
        return True

    def _maybe_show_multiview_info(self) -> None:
        """One-time notice that multiview needs enough provider connections,
        with a 'don't show again' opt-out (ui/message_box.py, in the theme's
        colours - a box drawn dark by hand read black on a light theme)."""
        if self.settings.value("mv_info_seen", "false") == "true":
            return
        d = message_box.MessageDialog(self, tr("mv_info_title"), tr("mv_info_body"),
                                      kind=message_box.INFO)
        cb = d.add_check(tr("dont_show_again"))
        message_box.run(d)
        if cb.isChecked():
            self.settings.setValue("mv_info_seen", "true")

    def _maybe_close_multiview_for_playback(self) -> None:
        """Starting playback in the main window while multiview streams run:
        offer to close multiview so its provider connections are freed (on a
        tight connection limit the new stream would otherwise be refused).
        Keeping both is allowed - an account with spare simultaneous
        connections can - and that answer sticks for this multiview window,
        so zapping doesn't re-ask on every channel."""
        win = self._multiview_win
        if win is None or not any(c.url for c in win.cells):
            return
        # Settings can pre-answer the question: always close multiview
        # silently, or always keep it (no dialog either way).
        mode = str(self.settings.value("mv_conflict_mode", "ask"))
        if mode == "keep":
            return
        if mode == "close":
            self._close_multiview()
            return
        if getattr(win, "_conflict_kept", False):
            return
        # Close the default (Enter), Keep for Escape and the window's close.
        got = message_box.choose(
            self, tr("mv_conflict_title"), tr("mv_conflict_body"),
            [(tr("mv_keep"), message_box.NORMAL), (tr("mv_close"), message_box.PRIMARY)],
            default=1, escape=0)
        if got == 1:
            self._close_multiview()
        else:
            win._conflict_kept = True

    def _mv_recording_may_end(self, url: str, title: str) -> bool:
        """What plays docked is recorded: asked as a change of channel asks
        it - the cell takes its connection, the same channel's too."""
        jobs = getattr(getattr(self, "rec", None), "jobs", None) or ()
        if not any(j.get("inplayer") and j.get("status") == "recording" for j in jobs):
            return True
        same = url == getattr(getattr(self, "player", None), "current_url", None)
        if not url.startswith(("http", "rtsp")):
            url = "http:" + url         # a file or a udp stream ends the recording too
        return self._guard_rec_switch(url + "#" if same else url, title)

    def _stop_docked_for_multiview(self) -> None:
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None):
            return
        try:
            self.rec.finish_all_inplayer("multiview")
        except Exception:
            pass
        try:
            # A channel read through the paired home server: let go there at
            # once, not after its grace - the cell opens its own (mw_home_watch).
            hand = getattr(self, "_hsw_hand_over", None)
            # Music beside it stays beside it (mw_side_music).
            moving = getattr(self, "_sm_stop_moving", None)
            stop = partial(moving, p.stop) if callable(moving) else p.stop
            if callable(hand):
                hand(stop)
            else:
                stop()
        except Exception:
            pass
        # No wake release here: multiview takes the screen over right away
        # and keeps the lock (see add_to_multiview).
        self._apply_play_icon()

    def _apply_multiview_settings(self) -> None:
        """Push freshly saved Settings → Multiview values into a live window
        (auto-hide delay, seek step, window flags). A changed grid size needs
        a rebuild - close the window so the next open uses the new layout."""
        win = self._multiview_win
        if win is None:
            return
        if mv_layout.parse(self.settings.value("mv_cells", 4)) != win.layout_name \
                and not getattr(win, "from_set", False):
            self._close_multiview()
            return
        win.apply_settings()
        win._apply_flags()

    def _close_multiview(self, hand_back: bool = False) -> None:
        """Multiview closed. *hand_back* (the person closed it - its window,
        or the Multiview entry again): the cell they were following goes on
        in the window (`_mv_hand_back_pick`). Never when multiview made way
        for something played in the window, nor while the window plays."""
        win = self._multiview_win
        if win is None:
            return
        from .gamescope_origin import keeps_sizes
        if self.settings.value("mv_remember_geo", "true") == "true" and keeps_sizes():
            self.settings.setValue("mv_geometry", win.saveGeometry())   # not gamescope's (#60)
        gen = getattr(self, "_profile_gen", 0)
        back = self._mv_hand_back_pick(win) if hand_back else None
        self._mv_docked = {}
        self._multiview_win = None
        for c in win.cells:
            c.shutdown()
        win.deleteLater()
        if not getattr(getattr(self, "player", None), "current_url", None):
            self.wake.release()
        if back is not None:
            # Every cell's connection let go first, so the window's stream
            # is never one more than the account allows.
            self._mv_back = back
            QTimer.singleShot(400, partial(self._mv_hand_back_due, gen))

    def _mv_hand_back_pick(self, win) -> dict | None:
        """What the cell being followed plays, and where: the one heard (the
        focused cell, else the first not muted), else the focused, else the
        first that plays. None while the window's own player plays."""
        if getattr(getattr(self, "player", None), "current_url", None):
            return None
        cells = [c for c in win.cells if c.url]
        if not cells:
            return None
        foc = win._focused if win._focused in cells else None
        heard = [c for c in cells if not c.is_muted()]
        cell = (foc if foc is not None and not foc.is_muted() else None) \
            or (heard[0] if heard else None) or foc or cells[0]
        finite = False
        m = cell.video.mpv
        try:
            finite = bool(m is not None and m.duration and float(m.duration) > 1) \
                and not cell._ts_capable
        except Exception:
            finite = False
        url = getattr(cell, "_live_url", None) or cell.url
        sent = (getattr(self, "_mv_docked", None) or {}).get(url)
        return {"url": url,
                "title": cell.title or "", "item": dict(cell._item or {}),
                "client": cell._client, "finite": finite,
                "pos": cell.resume_pos() if finite else 0.0,
                "sent": dict(sent) if isinstance(sent, dict) else None}

    def _mv_hand_back_due(self, gen: int | None = None) -> None:
        # The next profile may already have a return of its own waiting.
        if gen is not None and gen != getattr(self, "_profile_gen", 0):
            return
        back, self._mv_back = getattr(self, "_mv_back", None), None
        player = getattr(self, "player", None)
        # The app closing (its window hidden), or something started meanwhile.
        if back is None or not self.isVisible() or player is None \
                or getattr(player, "current_url", None):
            return
        it = back["item"]
        sent = back.get("sent")
        log.info("multiview: closed - the cell followed goes on in the window")
        if sent:
            self._mv_hand_back_title(back, sent)
            return
        if not back["finite"]:
            if back["client"] is self.client and it.get("stream_id") is not None:
                self.play_live_channel(it)       # a fresh address, as a zap
            else:
                self._start_playback(back["url"], back["title"] or it.get("name") or "",
                                     it.get("stream_icon"), self._item_key(it) if it else back["url"],
                                     "live", item=it or None)
            return
        kind = self._play_kind_for(it) if (it.get("_kind") or it.get("_ekind")) else "movie"
        key = self._item_key(it) if it else back["url"]
        # Where the cell got to, without the resume question (as Continue).
        self._sp_start_once = (key, back["pos"]) if back["pos"] > 0 else None
        try:
            self._start_playback(back["url"], back["title"], it.get("stream_icon") or it.get("cover"),
                                 key, kind, item=it or None)
        finally:
            self._sp_start_once = None

    def _mv_hand_back_title(self, back: dict, sent: dict) -> None:
        """The window's own title, sent to a cell, back in the window as it
        was played (_mv_note_docked): an episode with its series as its
        context and what plays on after it, a downloaded one from its file
        (_dl_start), where the cell got to without the resume question."""
        kind, key = str(sent.get("kind") or "movie"), sent.get("key")
        it = sent.get("item") or back.get("item") or None
        pos = float(back.get("pos") or 0.0)
        self._sp_start_once = (key, pos) if pos > 0 else None
        episode = kind == "episode"
        saved = getattr(self, "series_ctx", None)
        if episode:
            self.series_ctx = sent.get("series_ctx") or saved
            self._ep_queue_override = list(sent.get("ep_queue") or [])
            self._ep_index_override = sent.get("ep_index", -1)
        start = (getattr(self, "_dl_start", None) if kind in ("movie", "episode") else None) \
            or self._start_playback
        web = sent.get("web_file")
        if kind == "web" and web:
            # The page's sound and headers kept with the title - the window's
            # last pick may be another stream's since (mw_webstreams._web_arm).
            self._web_pick = {"url": back["url"], "audio": web[0], "headers": dict(web[1])}
            if sent.get("web_live"):
                self._web_pick["live"] = True
        try:
            start(back["url"], sent.get("title") or back.get("title") or "", sent.get("icon"),
                  key, kind, item=it)
        finally:
            self._sp_start_once = None
            if episode:
                self.series_ctx = saved
                # Taken by a start that went ahead; one that did not leaves
                # nothing for the next episode played from a list.
                self._ep_queue_override = None
                self._ep_index_override = -1

    # -- saved sets ---------------------------------------------------------------------

    def _mv_sets(self) -> list[dict]:
        return mv_layout.parse_sets(self.settings.value(mv_layout.SETS_KEY, ""))

    def _mv_sets_menu(self, menu) -> None:
        """A cell's menu: "Save this set…", and the sets kept - each opens."""
        win = self._multiview_win
        menu.addAction(tr("mv_set_save"), self._mv_save_set).setEnabled(
            win is not None and any(c.url for c in win.cells))
        sets = self._mv_sets()
        if not sets:
            return
        sub = submenu(menu, tr("mv_sets"))
        for st in sets:
            # A name the person typed: "&" is a word, not Qt's mark.
            sub.addAction(st["name"].replace("&", "&&"),
                          lambda _c=False, n=st["name"]: self._mv_open_set(n))
        sub.addSeparator()
        rm = submenu(sub, tr("mv_set_remove"))
        for st in sets:
            rm.addAction(st["name"].replace("&", "&&"),
                         lambda _c=False, n=st["name"]: self._mv_remove_set(n))

    def _mv_save_set(self) -> None:
        """The grid's layout and each cell's channel kept under a name the
        person gives - never what plays privately."""
        win = self._multiview_win
        if win is None:
            return
        if privacy.private():
            self._show_toast(tr("mv_set_private"), 4000)
            return
        cells: list = []
        for c in win.cells:
            it = c._item if isinstance(getattr(c, "_item", None), dict) else {}
            sid = it.get("stream_id")
            key = self._item_key(it) if it else None
            if c.url is None or sid is None or privacy.playback_private("live", key):
                cells.append(None)
                continue
            cells.append({"source": str(getattr(c, "source_id", "") or ""), "stream": str(sid),
                          "name": c.title or str(it.get("name") or "")})
        if not any(cells):
            self._show_toast(tr("mv_set_empty"), 4000)
            return
        sets = self._mv_sets()
        name, ok = message_box.get_text(win, tr("mv_set_save_title"), tr("mv_set_name"),
                                        tr("mv_set_default", n=len(sets) + 1),
                                        max_length=mv_layout.NAME_MAX)
        if not ok or not name.strip():
            return
        kept = mv_layout.with_set(sets, name, win.layout_name, cells)
        self.settings.setValue(mv_layout.SETS_KEY, mv_layout.dump_sets(kept))
        log.info("multiview: a set of %d channels kept", sum(1 for c in cells if c))
        self._show_toast(tr("mv_set_saved", name=kept[0]["name"]), 3000)

    def _mv_remove_set(self, name: str) -> None:
        self.settings.setValue(mv_layout.SETS_KEY,
                               mv_layout.dump_sets(mv_layout.without(self._mv_sets(), name)))

    def _mv_open_set(self, name: str) -> None:
        """A saved set: the grid in its layout, its channels of the source
        in use looked up among what the lists show (off the window's thread)
        and added to their cells."""
        st = next((x for x in self._mv_sets() if x["name"] == name), None)
        if st is None or not self._multiview_available():
            return
        here = self._mv_source()
        wanted = {i: c for i, c in enumerate(st["cells"]) if c}
        mine = {i: c for i, c in wanted.items() if not c["source"] or c["source"] == here}
        other = len(wanted) - len(mine)
        if other:
            self._show_toast(tr("mv_set_other_source", n=other), 6000)
        if not mine:
            return
        from .mw_commands import _rows_job
        client, gen = self.client, getattr(self, "_profile_gen", 0)

        def found(rows) -> None:
            if client is not self.client or gen != getattr(self, "_profile_gen", 0):
                return
            by_id = {str(r.get("stream_id")): r for r in self._chno_rows(list(rows or []))
                     if isinstance(r, dict)}
            hits = {i: by_id[c["stream"]] for i, c in mine.items() if c["stream"] in by_id}
            if not hits:
                self._show_toast(tr("mv_set_none_found"), 4000)
                return
            # Over the account's limit, or with none known: asked once for
            # the whole set, before the grid there is gives way to it.
            ok_set = getattr(self, "_conn_ok_set", None)
            agreed = ok_set(sorted(hits)) if callable(ok_set) else set()
            if agreed is None:
                return
            if self.settings.value("mv_stop_docked", "true") == "true" \
                    and not self._mv_recording_may_end("set:", name):
                return
            if self._multiview_win is not None:
                self._close_multiview()
            win = self._ensure_multiview_window(st["layout"])
            win.from_set = True
            win.set_agreed = agreed
            for i, it in sorted(hits.items()):
                self._add_channel_to_multiview(it, cell=i)

        run_async(self.pool, _rows_job(self, client), found,
                  lambda _e=None: self._show_toast(tr("mv_set_none_found"), 4000))

    def _close_multiview_if_active(self) -> None:
        if self._multiview_win is not None:
            self._close_multiview()
