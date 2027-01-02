"""Extracted from main_window.py (mixin); MainWindow inherits this.

Verbatim move - self.* access and behaviour unchanged.
"""

from __future__ import annotations

from functools import partial

from .dialogs import ContentManagerDialog
from .mw_fav_folders import FAV_NEW, fav_cat_group
from ..core import source_load
from ..core.every_source import CATEGORY as XS_CATEGORY
from ..core.stores import FAV_DEFAULT_GROUP
from ..i18n import tr
from . import message_box
from .message_box import confirm
from .widgets import submenu
from PyQt6 import sip
from PyQt6.QtCore import QItemSelectionModel, Qt, QTimer
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QMenu


class _ContextMenuMixin:
    """MainWindow mixin: the right-click context menus for the channel/category lists."""
    def _context_menu(self, pos, item=None, row: int = -1, at=None) -> None:
        """The list's right click at *pos*. With *item*: the same menu for a
        row shown elsewhere - a card of the Movies place, a film page's ⋯ -
        at the global point *at*; *row* is its row in the list (a selection
        there is what the favourite actions take), -1 for none."""
        if item is None:
            idx = self.listw.indexAt(pos)
            if not idx.isValid():
                return
            it = self.list_model.item_at(idx.row())
            if not it:
                return
            # Select (highlight) the right-clicked row so it's clear which
            # item the menu acts on. The _rmb_selecting guard stops the
            # live-channel autoplay preview from firing, so right-clicking a
            # channel highlights it without starting playback or interrupting
            # whatever is already playing.
            # A row inside a multi-selection keeps the selection: the menu then
            # acts on all of it.
            sm = self.listw.selectionModel()
            self._rmb_selecting = True
            if sm.isSelected(idx) and len(sm.selectedRows()) > 1:
                sm.setCurrentIndex(idx, QItemSelectionModel.SelectionFlag.NoUpdate)
            else:
                self.listw.setCurrentIndex(idx)
            self._rmb_selecting = False
            row = idx.row()
        else:
            it = item
        if at is None:
            at = (self.listw.viewport().mapToGlobal(pos) if pos is not None
                  else QCursor.pos())
        if self.mode == "rec":
            self._rec_context_menu(pos, it, at=at)
            return
        if self.mode == "local":
            self._local_context_menu(pos, it, at=at)
            return
        # A station or a web stream, in Radio, Favourites or History.
        if (self.mode == "radio"
                or (it.get("_kind") or it.get("_ekind")) in ("radio", "web")):
            self._radio_context_menu(pos, it, at=at)
            return
        # Another source's channel in Every source: a menu of its own - none
        # of the source in use's actions apply to it (mw_every_source).
        if it.get("_xs"):
            self._xs_menu(it, at)
            return
        if it.get("_tv_head"):
            return                      # a source's heading there: no menu
        self._list_item_menu(row, it, at)

    def _list_item_menu(self, row: int, it: dict, at) -> None:
        """The menu of the list's row *row* (*it*; -1: a row of the list's
        kind shown elsewhere - the Series place's rows), at the screen's
        point *at*, in the order a person looks for things: Play (and the
        row off Continue watching or History); the favourite, Watch later
        and Download; Record, Remind me and the archive - or the watched
        marks; Show in the guide, multiview, Cast and the external players;
        then Edit ▸, the box's own ▸, Nerd ▸ and the address. Its favourite
        actions take every row selected with it."""
        m = QMenu(self)
        orig = it
        # History / Watch Later / Watched and "All favorites" rows are
        # snapshots of channels, movies or series - their own kind decides
        # which actions they get.
        content_kind, it = self._row_content_kind(orig)
        live = content_kind in ("live", "fav") and it.get("stream_id") is not None
        series_list = self.mode == "series" and not self.series_ctx

        # -- Play, and the row off the list it is in
        m.addAction(tr("btn_play"), lambda: self.play_item(orig))
        if live and not orig.get("_xs"):
            self._hs_host_action(m, it)
            if row >= 0 and self.mode == "live":
                from .mw_variants import row_actions
                row_actions(self, m, orig)
        elif not orig.get("_xs") and content_kind in ("vod", "movie", "series", "episode"):
            if it.get("id") is not None and (it.get("_series_ctx") or self.series_ctx):
                self._hs_host_action(m, it, "episode", it.get("_series_ctx") or self.series_ctx)
            elif content_kind in ("vod", "movie"):
                self._hs_host_action(m, it, "movie")
            elif it.get("series_id") is not None:
                self._hs_host_action(m, it, "series")
        if orig.get("_resume_pos") is not None:
            m.addAction(tr("ctx_continue_remove"),
                        lambda it=orig: self._remove_continue(it))
        if self.mode == "history":
            m.addAction(tr("ctx_remove_from_history"),
                        lambda: self._remove_history_selected(it))

        # -- what to keep: the favourite, Watch later, Download
        m.addSeparator()
        self._menu_favorite(m, row, it, content_kind)
        self._menu_watch_later(m, it)
        # Download a film or an episode, a series' every episode - or what
        # its download is (mw_downloads).
        dl_menu = getattr(self, "_dl_item_menu", None)
        if dl_menu is not None:
            dl_menu(m, it, content_kind)

        # -- a channel's programmes, or a title's watched marks
        m.addSeparator()
        if live:
            self._build_record_menu(submenu(m, tr("rec_record")), it)
            # A reminder for its upcoming programme, beside the record
            # options - the set the "stream hasn't started yet" prompt offers.
            m.addAction(tr("upcoming_remind"),
                        lambda it=it: self._remind_upcoming(it))
            if self._timeshift_days(it):
                self._build_timeshift_menu(
                    submenu(m, tr("tooltip_timeshift")), it)
            elif self._ts_provider_flagged(it):
                # The provider flags this channel with catch-up but we've
                # learned (or wrongly learned) it as broken, so its ◀◀ marker
                # is hidden. Offer a per-channel reset to bring it back.
                m.addAction(tr("ts_reset_channel"),
                            lambda it=it: self._reset_channel_timeshift(it))
        self._menu_watched(m, it)

        # -- where else it can go
        m.addSeparator()
        if live:
            m.addAction(tr("cat_show_in_guide"),
                        lambda it=it: self._show_channel_in_guide(it))
            self._menu_multiview(m, it)
        if not series_list:
            m.addAction(tr("ctx_cast_to_chromecast"),
                        lambda: self._cast_pick(orig))
        m.addAction(tr("own_window_open"),
                    lambda: self.play_item(orig, external=True))

        # -- the rest: Edit ▸, the box ▸, Nerd ▸, the address
        m.addSeparator()
        self._menu_edit(m, it)
        # A box source's own actions (zap, wake, standby; its recordings).
        self._box_channel_menu(m, orig)
        if live:
            self._menu_nerd(m, it, orig)
        if not series_list and self.mode != "history":
            if self._link_waits(partial(self._stream_for, it)) is not None:
                # Slow to get - a media server would open the channel for
                # it, a portal ask create_link: asked only when chosen.
                m.addAction(tr("ctx_copy_stream_url"), partial(self._copy_row_address, it))
            else:
                url, _ = self._stream_for(it)
                if url:
                    m.addAction(
                        tr("ctx_copy_stream_url"),
                        lambda: QApplication.clipboard().setText(url))
        # From the detail form's More: what only it adds (its trailer).
        extras = getattr(self, "_md_menu_extras", None)
        if extras is not None:
            extras(m)
        m.exec(at)
        m.deleteLater()

    # -- the menu's parts ------------------------------------------------------------

    def _menu_favorite(self, m: QMenu, row: int, it: dict, content_kind: str) -> None:
        """Add to (or Remove from) favorites, Add to folder ▸, Move to ▸ in
        the Favorites view, a series' Follow - every row selected with it."""
        batch = self._fav_batch(row, it, content_kind)
        many = f" ({len(batch)})" if len(batch) > 1 else ""
        if content_kind in ("live", "fav") and it.get("stream_id") is not None:
            # Every category works the same: a one-click "Add to favorites"
            # (into the default bucket), an "Add to folder" submenu for any
            # user-made folders, and Remove when it's already a favorite.
            if (content_kind == "fav"
                    or self.favs.is_favorite(it.get("stream_id"))):
                m.addAction(tr("ctx_remove_from_favorites") + many,
                            lambda: self._fav_remove_many("chan", batch))
            else:
                m.addAction(tr("ctx_add_to_favorites") + many,
                            lambda: self._fav_add_many(
                                "chan", batch, FAV_DEFAULT_GROUP))
            self._add_fav_folder_menu(m, "chan", batch, self.favs, many)
            self._add_fav_move_menu(m, "chan", batch, many)
        elif content_kind == "vod" and it.get("stream_id") is not None:
            if self.movie_favs.is_favorite(it.get("stream_id")):
                m.addAction(tr("ctx_remove_from_favorites") + many,
                            lambda: self._fav_remove_many("movie", batch))
            else:
                m.addAction(tr("ctx_add_to_favorites") + many,
                            lambda: self._fav_add_many(
                                "movie", batch, FAV_DEFAULT_GROUP))
            self._add_fav_folder_menu(m, "movie", batch, self.movie_favs, many)
            self._add_fav_move_menu(m, "movie", batch, many)
        elif content_kind == "series" and it.get("series_id") is not None:
            if self.series_favs.is_favorite(it.get("series_id")):
                m.addAction(tr("ctx_remove_from_favorites") + many,
                            lambda: self._fav_remove_many("series", batch))
            else:
                m.addAction(tr("ctx_add_to_favorites") + many,
                            lambda: self._fav_add_many(
                                "series", batch, FAV_DEFAULT_GROUP))
            self._add_fav_folder_menu(
                m, "series", batch, self.series_favs, many)
            self._add_fav_move_menu(m, "series", batch, many)
            self._add_follow_action(m, it)
        elif content_kind == "episode" and self.series_ctx:
            self._add_follow_action(m, self.series_ctx)

    def _menu_watch_later(self, m: QMenu, it: dict) -> None:
        """Watch later on or off, for movies and shows (not episodes) - also
        from within the Watch Later view, whose row's _kind maps it back to
        vod/series, which is what makes 'remove from Watch Later' reachable.
        It works without TMDB (a snapshot keyed on the provider's stream_id);
        TMDB only gates the '+ Trakt' variants (Trakt's watchlist is
        tmdb-keyed)."""
        wl_kind = None
        if not self.series_ctx:
            if self.mode in ("vod", "series"):
                wl_kind = self.mode
            elif self.mode == "watchlist":
                wl_kind = it.get("_kind")
            elif self.mode == "history":
                wl_kind = "vod" if it.get("_kind") == "movie" else None
        if wl_kind not in ("vod", "series"):
            return
        on_list = self.is_on_watchlist(it, wl_kind)
        trakt_ok = bool(self._watch_accounts()) and self.tmdb is not None
        if on_list:
            m.addAction(
                tr("ctx_watchlist_remove"),
                lambda it=it, k=wl_kind: self._remove_watchlist(it, k, False))
            if trakt_ok:
                m.addAction(
                    self._account_action("ctx_watchlist_remove"),
                    lambda it=it, k=wl_kind: self._remove_watchlist(it, k, True))
        else:
            m.addAction(
                tr("ctx_watchlist_add"),
                lambda it=it, k=wl_kind: self._add_watchlist(it, k, False))
            if trakt_ok:
                m.addAction(
                    self._account_action("ctx_watchlist_add"),
                    lambda it=it, k=wl_kind: self._add_watchlist(it, k, True))

    def _menu_watched(self, m: QMenu, it: dict) -> None:
        """Mark as watched (or not) - a 'local only' one, and with Trakt or
        Simkl signed in one that also tells them. The local flag needs no
        TMDB (it keys on the provider's stream_id without one); the '+ Trakt'
        variants need a tmdb id, from a resolver or one the row carries
        (Watch Later / Watched snapshots)."""
        eff_mode = self.mode
        if self.mode in ("watchlist", "watched"):
            eff_mode = it.get("_kind") or "vod"
        elif self.mode == "history":
            # History stores 'movie'/'episode'/'live'; only movies get the
            # marks here (episodes lack the season/episode data they need).
            eff_mode = "vod" if it.get("_kind") == "movie" else None
        if not (eff_mode == "vod" or (eff_mode == "series" and not self.series_ctx)
                or self.series_ctx):
            return
        trakt_ok = bool(self._watch_accounts()) and (
            self.tmdb is not None or isinstance(it.get("_tmdb_id"), int))
        if self.series_ctx:
            mark, unmark = self._mark_episode_watched, self._unmark_episode_watched
            watched = self.is_episode_watched(it)
        elif eff_mode == "vod":
            mark, unmark = self._mark_movie_watched, self._unmark_movie_watched
            watched = self.is_movie_watched(it)
        else:
            # Series list item: local-only 'seen the whole show'. Trakt has
            # no whole-show watched primitive, only per-episode.
            mark, unmark = self._mark_series_watched, self._unmark_series_watched
            watched = self.show_watched_count(it) > 0
        if watched:
            m.addAction(tr("ctx_unmark_watched"), lambda it=it: unmark(it, False))
            if trakt_ok:
                m.addAction(self._account_action("ctx_unmark_watched"),
                            lambda it=it: unmark(it, True))
        else:
            m.addAction(tr("ctx_mark_watched"), lambda it=it: mark(it, False))
            if trakt_ok:
                m.addAction(self._account_action("ctx_mark_watched"),
                            lambda it=it: mark(it, True))

    def _menu_multiview(self, m: QMenu, it: dict) -> None:
        """Add to multiview ▸: each grid window with the channel it holds now,
        so you know what you would replace; as many as Settings > Multiview
        says (2/4/6/9)."""
        mv = submenu(m, tr("mv_add"))
        mvw = getattr(self, "_multiview_win", None)
        for n in range(self._multiview_cell_count()):
            occupant = ""
            if mvw is not None and n < len(mvw.cells) and mvw.cells[n].title:
                occupant = f"  —  {mvw.cells[n].title}"
            mv.addAction(tr("mv_cell", n=n + 1) + occupant,
                         lambda it=it, n=n: self._add_channel_to_multiview(it, n))

    def _menu_edit(self, m: QMenu, it: dict) -> None:
        """Edit channel ▸ (Edit ▸ for a film or a series) in the lists that
        have it: rename, match on TMDB, text and background colour, hide,
        and put back - a guide channel kept from a match back to the
        automatic too - what is changed by hand, in one place."""
        if self.mode not in ("live", "vod", "series") or self.series_ctx:
            return
        ov_mode = self.mode
        key = self._item_key(it)
        sub = submenu(m, tr("ctx_edit_channel") if ov_mode == "live" else tr("ctx_edit_title"))
        sub.addAction(
            tr("ctx_rename_channel") if ov_mode == "live" else tr("ctx_rename"),
            lambda: self._rename_channel(ov_mode, key, it))
        if ov_mode in ("vod", "series") and self.tmdb:
            sub.addAction(tr("ctx_match_tmdb"),
                          lambda: self._open_tmdb_match_dialog(it, ov_mode))
        _palette = ((tr("color_default"), ""),
                    (tr("accent_blue"), "#4C8DFF"),
                    (tr("accent_green"), "#2FBF71"),
                    (tr("accent_orange"), "#FF9F43"),
                    (tr("accent_red"), "#FF5C5C"),
                    (tr("accent_purple"), "#8E6BFF"),
                    (tr("accent_teal"), "#2AC3C3"),
                    (tr("accent_pink"), "#FF5C8A"))
        color_menu = submenu(sub, tr("ctx_set_color"))
        for label, hexv in _palette:
            color_menu.addAction(
                label, lambda c=hexv: self._set_item_color(ov_mode, key, color=c))
        bg_menu = submenu(sub, tr("ctx_set_bg_color"))
        for label, hexv in _palette:
            bg_menu.addAction(
                label, lambda c=hexv: self._set_item_color(ov_mode, key, bgcolor=c))
        sub.addSeparator()
        sub.addAction(
            tr("ctx_hide_channel") if ov_mode == "live" else tr("ctx_hide"),
            lambda: self._hide_channel(ov_mode, key))
        # A guide channel kept from Match channels to the guide: its way
        # back, for everyone (Nerd's own by hand is under Nerd ▸).
        matched = ov_mode == "live" and self._guide_match_kept(it)
        if self.channel_ov.get(ov_mode, key) or self.channel_ov.has_overrides(ov_mode) or matched:
            sub.addSeparator()
        if matched:
            sub.addAction(tr("gm_back_auto"), lambda: self._guide_match_back(it))
        if self.channel_ov.get(ov_mode, key):
            sub.addAction(tr("ctx_reset_channel"),
                          lambda: self._reset_channel(ov_mode, key))
        if self.channel_ov.has_overrides(ov_mode):
            sub.addAction(tr("ctx_restore_defaults"),
                          lambda: self._restore_default_channels(ov_mode))

    def _menu_nerd(self, m: QMenu, it: dict, orig: dict) -> None:
        """Nerd ▸ - only while Nerd has something for the channel: its own
        number, the guide channel chosen by hand, how it has been playing,
        the stream analysis of the one playing, its settings of its own."""
        sub = QMenu(tr("nerd_page"), m)
        self._chno_menu(sub, it)
        self._box_nerd_menu(sub, orig)
        self._health_channel_menu(sub, it)
        self._tsa_channel_menu(sub, it)
        self._chanprefs_menu(sub, it)
        if sub.actions():
            m.addMenu(sub)

    def _show_channel_in_guide(self, it: dict) -> None:
        """The guide, on this channel's row - the menu's Show in the guide,
        as the channel card's (mw_detail_channel)."""
        self._open_epg_guide()
        grid = getattr(self, "_guide_grid", None)
        if grid is not None and self._guide_page_showing():
            QTimer.singleShot(0, lambda g=grid, ch=it: None if sip.isdeleted(g)
                              else g.scroll_to_channel(ch))

    # -- channel customizations ----------------------------------------------------

    def _rename_channel(self, mode: str, key, it) -> None:
        if key is None:
            return
        current = self.channel_ov.display_name(
            mode, key, it.get("name") or it.get("title") or "")
        name, ok = message_box.get_text(
            self, tr("ctx_rename_channel"), tr("cm_new_name"), text=current)
        if ok:
            self.channel_ov.update(mode, key, name=name.strip())
            self._apply_filter()

    def _hide_channel(self, mode: str, key) -> None:
        if key is None:
            return
        self.channel_ov.update(mode, key, hidden=True)
        self._apply_filter()

    def _reset_channel(self, mode: str, key) -> None:
        self.channel_ov.update(mode, key, name="", hidden=False,
                               color="", bgcolor="")
        self._apply_filter()

    def _set_item_color(self, mode: str, key, **fields) -> None:
        if key is None:
            return
        self.channel_ov.update(mode, key, **fields)
        self.list_model.refresh_all()
        self.listw.viewport().update()

    # -- channel numbers of the user's own (Nerd; core/channel_numbers.py) ---------

    def _chno_pid(self) -> str | None:
        # The demo's channels numbered under no stored source's id.
        own = getattr(self, "_own_source_id", None)
        if callable(own):
            return own()
        store = getattr(self, "playlist_store", None)
        return store.active_id if store is not None else None

    def _chno_shown(self, it: dict):
        """The number a row shows: the user's own while Nerd is on, else
        the source's. A favourite is a snapshot, so it is asked here."""
        from ..core import channel_numbers
        return channel_numbers.shown(it, channel_numbers.active(self._chno_pid()))

    def _chno_rows(self, rows: list[dict], kids: bool = True) -> list[dict]:
        """The channels a number may reach or be given: what the lists show
        - none from a hidden category, or a locked one while it is locked,
        nor one hidden by hand, nor (a kids profile) one for adults. The
        phone remote, the remote API and Home Assistant list and play these.
        *kids* False: the household's numbering, the same for everyone."""
        excluded = self.overrides.excluded_ids(
            "live", include_locked=not self.parental.session_unlocked)
        hidden = self.channel_ov.anything_hidden()
        keep = getattr(self, "_kids_keep", lambda _m: None)("live") if kids else None
        return [r for r in rows if r.get("stream_id") is not None and not r.get("_header")
                and str(r.get("category_id")) not in excluded
                and not (hidden and self._channel_hidden(r, "live"))
                and (keep is None or keep(r))]

    def _chno_menu(self, menu, it: dict) -> None:
        """Nerd: Set channel number… and, when it has one, Clear."""
        from ..core import channel_numbers, nerd
        pid = self._chno_pid()
        if not (nerd.current().on and pid and self.mode in ("live", "fav")):
            return
        menu.addAction(tr("chno_set"), lambda it=it: self._set_channel_number(it))
        if channel_numbers.get(self.settings, pid, it.get("stream_id")) is not None:
            menu.addAction(tr("chno_clear"), lambda it=it: self._clear_channel_number(it))

    def _set_channel_number(self, it: dict) -> None:
        from ..core import channel_numbers
        from .dialogs import ChannelNumberDialog
        pid, sid = self._chno_pid(), it.get("stream_id")
        if not pid or sid is None:
            return
        numbers = channel_numbers.stored(self.settings, pid)
        names = {str(r.get("stream_id")): r.get("name") or "" for r in (self.all_items or [])
                 if isinstance(r, dict)}
        start = (numbers.get(str(sid)) or channel_numbers.valid(channel_numbers.own_number(it))
                 or 1)

        def taken(n: int) -> tuple[bool, str]:
            other = channel_numbers.holder(numbers, n)
            if other is None or other == str(sid):
                return False, ""
            return True, names.get(other, "")
        name = it.get("name") or ""
        d = ChannelNumberDialog(self, name, start, taken)
        if not d.exec():
            return
        number = d.value()
        channel_numbers.set_number(self.settings, pid, sid, number)
        self._chno_refresh()
        self._show_toast(tr("chno_set_done", name=name, num=number), 3000)

    def _clear_channel_number(self, it: dict) -> None:
        from ..core import channel_numbers
        pid = self._chno_pid()
        if not pid or it.get("stream_id") is None:
            return
        channel_numbers.clear(self.settings, pid, it["stream_id"])
        self._chno_refresh()
        self._show_toast(tr("chno_cleared", name=it.get("name") or ""), 3000)

    def _chno_refresh(self) -> None:
        """The list on screen with the numbers as they are now. TV's rows
        are the source's own (numbered in place, as every fetch does);
        Favorites are snapshots, read through _chno_shown as they paint."""
        from ..core import channel_numbers
        if self.mode == "live" and self.all_items:
            channel_numbers.apply(self.all_items, self._chno_pid())
        self.list_model.refresh_all()
        self.listw.viewport().update()

    def _chno_settings(self, action: str, keep: bool, done) -> None:
        """Nerd > Channels and guide: "count", "all" (number every channel
        the lists show, in the source's order; *keep* the numbers set by
        hand) or "clear". *done* gets how many channels have a number now,
        or -1 when the channel list could not be read."""
        from ..core import channel_numbers
        from ..core.workers import run_async
        pid = self._chno_pid()
        if not pid:
            done(0)
            return
        if action == "clear":
            channel_numbers.clear_all(self.settings, pid)
            self._chno_refresh()
            done(0)
            return
        if action != "all":
            done(len(channel_numbers.stored(self.settings, pid)))
            return
        client = self.client

        def numbered(rows) -> None:
            if client is not self.client or self._chno_pid() != pid:
                done(-1)
                return
            got = channel_numbers.number_all(self.settings, pid,
                                             self._chno_rows(list(rows or []), kids=False), keep)
            self._chno_refresh()
            done(len(got))
        run_async(self.pool, lambda: client.live_streams(None), numbered, lambda _e=None: done(-1))

    def _open_tmdb_match_dialog(self, it: dict, kind: str) -> None:
        """Open the manual TMDB-match dialog for a movie/series and refresh
        the detail panel + list icon once the user picks (or clears) an
        override. kind is 'vod' for movies or 'series' for TV shows."""
        title = (it.get("name") or it.get("title") or "").strip()
        if not title or not self.tmdb:
            return

        def on_pick(_details) -> None:
            # Nudge the list model so the delegate re-queries the poster,
            # and rebuild the detail panel if this item is currently open.
            self.list_model.refresh_all()
            current = self.list_model.item_at(
                self.listw.currentIndex().row())
            if current and current is it:
                self._show_detail(it)

        from .tmdb_match import TmdbMatchDialog
        TmdbMatchDialog(self, title, kind, on_pick).exec()

    def _restore_default_channels(self, mode: str) -> None:
        if confirm(self, tr("ctx_restore_defaults").rstrip("."),
                   tr("msg_restore_defaults_body"), danger=True):
            self.channel_ov.reset_mode(mode)
            self._apply_filter()

    # -- favorites -----------------------------------------------------------------

    def _add_fav_folder_menu(self, menu, section: str, items: list,
                             store, suffix: str = "") -> None:
        """Shared 'Add to folder ▸ [folders…] / New folder…' submenu for all
        three categories, filing every one of *items*."""
        folder = submenu(menu, tr("ctx_add_to_folder") + suffix)
        for g in store.custom_groups():
            folder.addAction(
                g, lambda g=g: self._fav_add_many(section, items, g))
        if store.custom_groups():
            folder.addSeparator()
        folder.addAction(tr("ctx_new_folder"),
                         lambda: self._fav_add_many(section, items, None))

    def _account_action(self, base: str) -> str:
        """"Mark as watched + Trakt" - or + Simkl, or + both: the menu
        entry that also tells the accounts signed in."""
        name = self._accounts_name()
        if name == "Trakt":
            return tr(base + "_trakt")
        return tr(base + "_on", service=name)

    def _toggle_media_fav(self, item, section: str, add: bool,
                          group: str | None = None) -> None:
        """Add/remove a movie ('movie') or series ('series') favorite. *add*
        with no *group* files it into the default bucket; pass a folder name
        to file it there instead. Remove drops it from every folder. Mirrors
        to Trakt when connected and refreshes the affected view."""
        store = self.movie_favs if section == "movie" else self.series_favs
        ident = item.get(store.id_key)
        kind = "vod" if section == "movie" else "series"
        tid = self._tmdb_id_for_item(item, kind)
        if add:
            # Stamp the resolved tmdb id onto the stored snapshot so a
            # later Trakt push/remove doesn't need to re-resolve it.
            snap = dict(item)
            if isinstance(tid, int):
                snap["_tmdb_id"] = tid
            store.add(group or FAV_DEFAULT_GROUP, snap)
        else:
            store.remove(ident)
        # Mirror to the Trakt 'dopeIPTV Favorites' list when connected - the
        # account of the profile that asked, whoever is in use by the time
        # a TMDB id comes back.
        trakt = self.trakt
        if trakt.is_connected():
            if isinstance(tid, int):
                self._trakt_push(
                    (lambda: trakt.add_favorite(tid, kind)) if add
                    else (lambda: trakt.remove_favorite(tid, kind)))
            elif add and self.tmdb is not None:
                self._resolve_tmdb_id_async(
                    item, kind,
                    lambda rid, k=kind: self._trakt_push(
                        lambda: trakt.add_favorite(rid, k))
                    if isinstance(rid, int) else None)
        if (self.mode == "fav"
                and self._fav_section in (section, "all")
                and not add):
            # Reload so the removed row disappears - also in the grouped
            # "All" view, which shows movie/series rows too.
            cur = self.cat_list.currentItem()
            self._load_items(cur.data(Qt.ItemDataRole.UserRole) if cur
                             else (section, None))
        else:
            self.list_model.refresh_all()

    # -- parental control ----------------------------------------------------------

    def _request_unlock(self) -> bool:
        kids = getattr(self, "_profile_kids", None)
        if kids is not None and kids():
            return False        # a kids profile is never asked (mw_profiles)
        if self.parental.session_unlocked:
            return True
        if not self.parental.has_pin():
            return True
        # Wrong PINs are counted, and each makes the next try wait a little
        # longer (mw_profiles, core/pins.Tries): four digits are soon tried.
        must_wait = getattr(self, "_pin_must_wait", None)
        if callable(must_wait) and must_wait(["parental"], tr("parental_control")):
            return False
        pin, ok = message_box.get_text(
            self, tr("parental_control"), tr("parental_enter_pin"), password=True)
        if not ok:
            return False
        pin = pin.strip()
        if pin and self.parental.verify(pin):
            self.parental.session_unlocked = True
            tries = getattr(self, "_pin_tries", None)
            if callable(tries):
                tries().right("parental")
            return True
        was_wrong = getattr(self, "_pin_was_wrong", None)
        if pin and callable(was_wrong):
            was_wrong(["parental"], tr("msg_parental_title"))
        else:
            message_box.warning(self, tr("msg_parental_title"),
                                tr("msg_wrong_pin"))
        return False

    def _ensure_pin_configured(self) -> bool:
        if self.parental.has_pin():
            return True
        pin = self._ask_new_parental_pin(self, tr("pin_choose_prompt"))
        if pin:
            self.parental.set_pin(pin)
            return True
        return False

    def _ask_new_parental_pin(self, parent, prompt: str) -> str:
        """A new parental PIN asked for until it is long enough (or the
        person cancels: "")."""
        while True:
            pin, ok = message_box.get_text(parent, tr("parental_control"), prompt, password=True)
            pin = (pin or "").strip()
            if not ok or not pin:
                return ""
            if len(pin) >= self.parental.SHORTEST:
                return pin
            message_box.warning(parent, tr("parental_control"), tr("pin_too_short"))

    # -- category context menu -----------------------------------------------------

    def _cat_menu(self, pos) -> None:
        it = self.cat_list.itemAt(pos)
        data = it.data(Qt.ItemDataRole.UserRole) if it else None
        m = QMenu(self)

        if self.mode == "local":
            # Only a REGISTERED folder can be forgotten - a mounted share is
            # the OS's business and the "+" row manages nothing.
            if isinstance(data, str) and data in self._local_dirs():
                m.addAction(tr("local_remove"),
                            lambda: self._local_remove_folder(data))
                m.exec(self.cat_list.mapToGlobal(pos))
            return

        if self.mode == "fav":
            if not data:
                return
            section, group = data
            store = {"chan": self.favs, "movie": self.movie_favs,
                     "series": self.series_favs}.get(section)
            if store is None:      # the 'All' / Trakt rows manage nothing
                return
            if group and group != FAV_DEFAULT_GROUP:
                # A folder row: Edit folder… (its name, icon, colour and
                # lock - mw_fav_folders), its place among the folders, and
                # Remove.
                self._fav_folder_menu_items(m, group, store.custom_groups())
                m.addSeparator()
                m.addAction(
                    tr("ctx_remove_folder", group=group),
                    lambda: self._remove_fav_folder(store, group))
            else:
                # A section header row: make a new folder under it.
                m.addAction(tr("ctx_new_folder"),
                            lambda: self._new_fav_folder(store))
            if section == "chan":
                m.addSeparator()
                m.addAction(tr("cat_show_in_guide"), lambda: self._guide_for_category(it))
            m.exec(self.cat_list.mapToGlobal(pos))
            return

        if self.mode not in ("live", "vod", "series"):
            return
        if data == FAV_NEW:
            m.addAction(tr("ctx_new_folder"), self._fav_new_folder_here)
            m.exec(self.cat_list.mapToGlobal(pos))
            return
        group = fav_cat_group(data)
        if group is not None:
            # A ★ row is a favourites folder, never a category of the
            # source's: its own menu - Edit folder… (its name, icon, colour
            # and lock), its place and Remove; ★ Favourites itself a new one.
            store = self._fav_cat_store()
            if store is None:
                return
            if group:
                self._fav_folder_menu_items(m, group, store.custom_groups())
                m.addSeparator()
                m.addAction(tr("ctx_remove_folder", group=group),
                            lambda: self._remove_fav_folder(store, group))
            else:
                m.addAction(tr("ctx_new_folder"), self._fav_new_folder_here)
            if self.mode == "live":
                m.addSeparator()
                m.addAction(tr("cat_show_in_guide"), lambda: self._guide_for_category(it))
            m.exec(self.cat_list.mapToGlobal(pos))
            return
        # Every source is no category of the source's: nothing to rename,
        # hide or lock (its guide and the source's own entries stay).
        # Nor is With catch-up.
        if data is not None and data not in (XS_CATEGORY, "__catchup__"):
            cid = data
            m.addAction(tr("ctx_rename_category"),
                        lambda: self._rename_category(cid))
            m.addAction(tr("ctx_set_icon"),
                        lambda: self._set_category_icon(cid))
            _palette = ((tr("color_default"), ""),
                        (tr("accent_blue"), "#4C8DFF"),
                        (tr("accent_green"), "#2FBF71"),
                        (tr("accent_orange"), "#FF9F43"),
                        (tr("accent_red"), "#FF5C5C"),
                        (tr("accent_purple"), "#8E6BFF"),
                        (tr("accent_teal"), "#2AC3C3"),
                        (tr("accent_pink"), "#FF5C8A"))
            color_menu = submenu(m, tr("ctx_set_color"))
            for label, hex_val in _palette:
                color_menu.addAction(
                    label,
                    lambda c=hex_val: self._set_category_color(cid, color=c))
            bg_menu = submenu(m, tr("ctx_set_bg_color"))
            for label, hex_val in _palette:
                bg_menu.addAction(
                    label,
                    lambda c=hex_val: self._set_category_color(cid, bgcolor=c))
            cov = self.overrides.get(self.mode, cid)
            if cov.get("color") or cov.get("bgcolor"):
                m.addAction(
                    tr("ctx_reset_color"),
                    lambda: self._set_category_color(cid, color="", bgcolor=""))
            m.addSeparator()
            m.addAction(tr("ctx_hide_category"),
                        lambda: self._set_category_flag(cid, hidden=True))
            if self.overrides.is_locked(self.mode, cid):
                m.addAction(
                    tr("ctx_unlock_category"),
                    lambda: self._unlock_category(cid))
            else:
                m.addAction(tr("ctx_lock_category"),
                            lambda: self._lock_category(cid))
            m.addSeparator()
        if self.mode == "live":
            if it is not None:
                m.addAction(tr("cat_show_in_guide"), lambda: self._guide_for_category(it))
            else:
                m.addAction(tr("btn_epg_guide"), self._open_epg_guide)
            m.addAction(tr("btn_refresh_epg"), self._refresh_epg_now)
            m.addSeparator()
        self._cat_sort_menu(m)
        m.addAction(tr("ctx_manage_categories"), self._open_content_manager)
        m.addSeparator()
        m.addAction(tr("menu_refresh_playlist"), self.refresh_playlist)
        m.exec(self.cat_list.mapToGlobal(pos))

    def _new_fav_folder(self, store) -> None:
        name, ok = message_box.get_text(
            self, tr("ctx_new_folder"), tr("prompt_folder_name"))
        name = (name or "").strip()
        if ok and name and name != FAV_DEFAULT_GROUP:
            store.ensure_group(name)
            self._fav_unfold_for(store)
            self._load_categories()

    def _remove_fav_folder(self, store, group: str) -> None:
        # Removing a locked folder takes its lock with it - the PIN guards that
        # just as it guards unlocking.
        if store.is_locked(group) and not self._request_unlock():
            return
        store.remove_group(group)
        self._load_categories()

    def _rename_category(self, cid) -> None:
        current = self.overrides.display_name(
            self.mode, cid,
            next((c.get("category_name", "") for c in self._raw_categories
                  if c.get("category_id") == cid), ""))
        name, ok = message_box.get_text(
            self, tr("cm_rename_title"), tr("cm_new_name"), text=current)
        if ok:
            self.overrides.update(self.mode, cid, name=name.strip())
            self._load_categories()

    def _set_category_icon(self, cid) -> None:
        current = self.overrides.get(self.mode, cid).get("icon", "")
        icon, ok = message_box.get_text(
            self, tr("set_cat_icon_title"), tr("set_cat_icon_prompt"),
            text=current)
        if ok:
            self.overrides.update(self.mode, cid, icon=icon.strip())
            self._load_categories()

    def _set_category_flag(self, cid, **fields) -> None:
        self.overrides.update(self.mode, cid, **fields)
        self._load_categories()
        self._refresh_nav_status()      # a locked series' new episodes

    def _set_category_color(self, cid, **fields) -> None:
        """Colour a category row without reloading the list, so the selection
        and scroll position stay put (a full reload jumps back to the top)."""
        from PyQt6.QtGui import QColor
        self.overrides.update(self.mode, cid, **fields)
        ovr = self.overrides.get(self.mode, cid)
        col, bg = ovr.get("color", ""), ovr.get("bgcolor", "")
        for i in range(self.cat_list.count()):
            item = self.cat_list.item(i)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == cid:
                item.setData(Qt.ItemDataRole.ForegroundRole,
                             QColor(col) if col else None)
                item.setData(Qt.ItemDataRole.BackgroundRole,
                             QColor(bg) if bg else None)
                break
        self.cat_list.viewport().update()

    def _lock_category(self, cid) -> None:
        if not self._ensure_pin_configured():
            return
        self.parental.lock_session()
        self._set_category_flag(cid, locked=True)

    def _unlock_category(self, cid) -> None:
        if not self._request_unlock():
            return
        self._set_category_flag(cid, locked=False)

    def _open_content_manager(self) -> None:
        if self.mode not in ("live", "vod", "series"):
            return
        cur = self.cat_list.currentItem()
        self._pending_cat_select = (cur.data(Qt.ItemDataRole.UserRole)
                                    if cur else self._pending_cat_select)
        ContentManagerDialog(
            self, self.mode, self._managed_categories(), self.overrides).exec()
        self._load_categories()
        self._refresh_nav_status()

    def _managed_categories(self) -> list:
        """The categories Manage categories… lists: all of them, and for an
        Xtream or Stalker source Uncategorized always - so Hide all others
        covers the rows of no category before a whole list was read, and a
        hidden one can always be shown again (core/source_load.offers_none,
        #62) - for a kids profile only those its lists show (none named for
        adults, none locked, never Uncategorized), as its category column
        has them."""
        cats = list(self._raw_categories or [])
        kids = getattr(self, "_profile_kids", None)
        if kids is None or not kids():
            source = getattr(self, "_active_source", None)
            if (self.mode in ("live", "vod", "series") and callable(source)
                    and source_load.offers_none(source())
                    and not any(str(c.get("category_id")) == source_load.NO_CATEGORY
                                for c in cats if isinstance(c, dict))):
                cats.append({"category_id": source_load.NO_CATEGORY,
                             "category_name": tr("cat_uncategorized")})
            return cats
        from ..core.profiles import adult_category
        cat_ok = getattr(self, "_kids_cat_ok", None)     # with what a grown-up allows
        out = []
        for c in cats:
            cid = c.get("category_id")
            own = c.get("category_name")
            name = self.overrides.display_name(self.mode, cid, str(own or ""))
            if adult_category(name, own) or self.overrides.is_locked(self.mode, cid):
                continue
            if callable(cat_ok) and not cat_ok(self.mode, cid, name, own):
                continue
            out.append(c)
        return out
