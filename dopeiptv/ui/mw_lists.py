"""The lists in the window (MainWindow mixin): a mode switched and what a
source has (``switch_mode``, ``_refresh_mode_availability``,
``_apply_mode_visibility``); the category column, its category kept per
mode (``_load_categories``, ``_category_changed``); the middle list
(``_load_items``; the combined views under their headings,
``_show_grouped``, the recordings' and the favourites'), as a grid or
rows (``_apply_list_layout``); what a row is called and how it is tinted
(``channel_display_name``, ``item_tint``); the catalogue as the lists show
it - hidden, locked, a kids profile's (``_visible_catalog``,
``_channel_hidden``); the filter (``_apply_filter``) and the status row's
count (``_count_text``); a row found and selected (``_try_select_key``,
``_reveal_item_in_list``).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QListWidgetItem

from ..core import source_load
from ..core.every_source import CATEGORY as XS_CATEGORY
from ..core.log import log
from ..core.stores import catalogue_cats, kept_place, lock_hides
from ..core.workers import run_async
from ..i18n import tr
from .channel_list import OWN_ROLE
from .mw_fav_folders import FAV_NEW, fav_cat_group
from .mw_local import ADD_ROWS
from . import playing_source
from .tv_place import guide_now_next
from .mw_smart_folders import _SmartFoldersMixin, origin as folder_origin


# Sentinel for "no pending category to reselect" - distinct from None, which
# is a real category id (the "All" row).
_UNSET = object()

#: The source's catalogue not read for the parental lock's held-back rows
#: (_lock_learn): asked again no sooner than this.
LOCK_RETRY_S = 60.0


# The status row's "123 channels", per kind of list.
_COUNT_KEYS = {
    "live": "count_channels", "vod": "count_movies",
    "series": "count_series", "episode": "count_episodes",
    "fav": "count_favorites", "history": "count_history",
    "rec": "rec_n_recordings", "watchlist": "count_watchlist",
    "watched": "count_watched", "local": "count_files",
    "radio": "count_stations",
}
# The kinds whose count has a word of its own for one (`<key>_one`).
_ONE_KEYS = frozenset({"live", "vod", "series", "rec"})

#: TV's own row of the channels with catch-up (#88), no category of the source's.
CATCHUP = "__catchup__"


class _ListsMixin(_SmartFoldersMixin):

    # -- modes and categories ------------------------------------------------------

    def switch_mode(self, mode: str) -> None:
        # Local files and Recordings are never a kids profile's, by any way
        # in (a key, the palette, a menu): mw_profiles.KIDS_NEVER.
        if mode in ("local", "rec") and getattr(self, "_profile_kids", lambda: False)():
            mode = "live"
        # Any mode switch shows the three-column window (in TV mode: where
        # leaving it lands - TV mode holds the window).
        if getattr(self, "_center_stack", None) is not None and not self._tv_land_on(0):
            self._center_stack.setCurrentIndex(0)
        # ... and from the Guide page to the list - unless the guide itself
        # tunes a channel: tune_from_guide's jump in the list runs under it.
        if not getattr(self, "_guide_hold", False):
            self._close_guide_page()
        self._close_series_page()       # a series' page gives way to the list
        getattr(self, "_close_mitt_page", lambda: None)()    # ...and Mine's page
        getattr(self, "_close_dl_page", lambda: None)()      # ...and Downloaded's
        getattr(self, "_close_music_page", lambda: None)()   # ...and Music's
        # ...and the Search page, unless the window moves on by itself (a
        # source switched to from it has no list of the mode shown).
        if not getattr(self, "_search_hold", False):
            self._close_search_page()
        # Watched is History's second filter: History is the entry lit.
        self._check_nav("guide" if self._guide_page_showing()
                        else "search" if self._search_page_showing()
                        else self._nav_key_for_mode(mode))
        self.mode = mode
        self.series_ctx = None
        self.back_btn.hide()
        self.clear_history_btn.setVisible(mode == "history")
        if mode in ("history", "watched"):
            self._history_filter = "watched" if mode == "watched" else "all"
        self._sync_history_chips()
        self._refresh_nav_status()
        hint = getattr(self, "_update_provider_hint", None)
        if callable(hint):
            hint()          # no source of one's own: said on its places
        if hasattr(self, "local_view_btn"):
            self.local_view_btn.setVisible(mode == "local")
            self.local_rescan_btn.setVisible(mode == "local")
            self._sync_local_view_btn()
        # Ctrl/Shift-click gathers rows wherever an action can take several
        # at once; in Favorites they can also be dragged to a folder.
        self.listw.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
            if mode in ("history", "rec", "live", "vod", "series", "fav")
            else QAbstractItemView.SelectionMode.SingleSelection)
        self.listw.set_fav_drag(mode == "fav")
        self.search.clear()
        self._sync_search_hint()
        self._load_categories()
        # Series is a place of the unified look where the list was, and so
        # are Local files (mw_place_local; what it shows watched on disk),
        # Radio (mw_place_radio) and Recordings (mw_place_rec).
        self._place_series_sync()
        self._place_local_sync()
        self._place_radio_sync()
        self._place_rec_sync()
        # The TV place's header over the live list only (mw_place_tv).
        sync = getattr(self, "_place_tv_sync", None)
        if sync is not None:
            sync()
        # Offline mode: TV says it needs the network (mw_offline).
        getattr(self, "_off_note_sync", lambda: None)()
        self._update_sync_btn()
        # Its place is the one shown now (mw_places) - under a page that
        # stays over it, the place it goes back to.
        self._mode_place(mode)
        # Opening Watched is a good moment to pull the latest Trakt
        # history (respects the 1 h TTL, so it's a no-op if just synced).
        if mode == "watched":
            self._maybe_sync_watched()

    def _refresh_mode_availability(self) -> None:
        """Hide a Browse mode (TV/Movies/Series) the active provider has no
        content for, so a live-only (or VOD-only) provider doesn't show empty
        sections. TV/Movies/Series are the Xtream API's three fixed types, so we
        probe each type's category list in the background; an empty list hides
        that mode. Fail-open: a probe that errors (or an all-empty result) leaves
        every mode shown, so a transient hiccup or an uncategorised provider
        never blanks a working section. Purely nav visibility - no effect on
        playback."""
        if not self.client:
            return
        self._avail_gen += 1
        gen = self._avail_gen
        self._mode_avail = {}
        if getattr(self.client, "offline", False):
            # Offline mode: every place stays where it is - TV saying it
            # needs the network, Movies and Series what is downloaded.
            self._nav_avail = {}
            self._apply_nav_visibility()
            return
        # Start from all-visible so a mode hidden for the previous provider
        # doesn't linger while the new provider's probes are in flight (an
        # entry the person took out of the sidebar stays out: mw_place_look).
        self._nav_avail = {}
        self._apply_nav_visibility()
        fns = {"live": getattr(self.client, "live_categories", None),
               "vod": getattr(self.client, "vod_categories", None),
               "series": getattr(self.client, "series_categories", None)}
        off = self._load_off()
        for key in off:
            # A kind the source does not load (core/source_load.py): hidden
            # at once, nothing asked.
            self._mode_avail[key] = False
        if off:
            self._apply_mode_visibility()
        for key, fn in fns.items():
            if fn is None or key in off:
                continue   # client doesn't offer this type -> leave it shown
            def done(cats, key=key, gen=gen):
                if gen != self._avail_gen:
                    return   # a newer provider/refresh superseded this probe
                self._mode_avail[key] = bool(cats)
                self._apply_mode_visibility()
            run_async(self.pool, fn, done, lambda _e: None)

    def _apply_mode_visibility(self) -> None:
        modes = ("live", "vod", "series")
        known = {m: self._mode_avail.get(m) for m in modes}
        # Fail open until we know at least one mode has content, so an all-empty
        # result (e.g. an auth glitch) never hides the whole Browse group.
        if not any(v is True for v in known.values()):
            # ...but a kind the source does not load is hidden all the same.
            off = self._load_off()
            self._nav_avail = {m: False for m in modes if m in off}
            if "live" in off:
                self._nav_avail["guide"] = False
            self._apply_nav_visibility()
            return
        # Hide only on a definite empty (False); unknown (None) stays. The
        # guide is TV's: a provider without channels has nothing in it.
        # (Its shortcut and menu entries still open it.)
        self._nav_avail = {m: known[m] is not False for m in modes}
        self._nav_avail["guide"] = known["live"] is not False
        self._apply_nav_visibility()
        # If the mode you're on just got hidden, move to the first visible one
        # (under the Search page or the Guide, which stay: the window moved,
        # not you - and the place shown stays theirs).
        if self.mode in modes and known[self.mode] is False:
            for m in modes:
                if known[m] is not False:
                    held = getattr(self, "_guide_hold", False)
                    self._search_hold = True
                    self._guide_hold = True
                    try:
                        self.switch_mode(m)
                    finally:
                        self._search_hold = False
                        self._guide_hold = held
                    break

    def _remembered_cat_row(self, default_row: int = 0) -> int:
        """The row holding the sub-category last visited in this section, or
        *default_row* when there is none (first visit) or it is gone (the
        provider dropped the category, a favourites group was renamed, a
        recordings folder was deleted). Ids come back from the provider as
        int or str interchangeably, so compare as strings as a fallback."""
        want = self._last_cat.get(self.mode, _UNSET)
        if want is _UNSET:
            return default_row
        for i in range(self.cat_list.count()):
            d = self.cat_list.item(i).data(Qt.ItemDataRole.UserRole)
            if d == want or (d is not None and want is not None
                             and not isinstance(d, tuple)
                             and str(d) == str(want)):
                return i
        return default_row

    def _select_remembered_cat(self, default_row: int = 0) -> None:
        self.cat_list.setCurrentRow(self._remembered_cat_row(default_row))

    def _own_row(self, text: str, data: Any, mark: str):
        """One of the app's own rows at the top of TV's, Movies' or Series'
        categories: its words, its drawn mark (ui/fav_icons.own_mark) - the
        mark's name kept in ``OWN_ROLE`` so a theme changed draws it anew
        (``_cat_marks_restyle``)."""
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, data)
        self._own_mark(item, mark)
        return item

    def _own_mark(self, item, mark: str) -> None:
        """*item* one of the app's own rows, with *mark* drawn before its words."""
        from . import fav_icons
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        item.setData(OWN_ROLE, mark)
        item.setIcon(fav_icons.own_mark(mark, dpr=dpr))

    def _cat_marks_restyle(self) -> None:
        """A theme changed: the marks of the app's own rows, and "+ New
        folder…", drawn again in its ink."""
        cats = getattr(self, "cat_list", None)
        if cats is None:
            return
        for i in range(cats.count()):
            it = cats.item(i)
            mark = it.data(OWN_ROLE)
            if isinstance(mark, str) and mark:
                self._own_mark(it, mark)
            elif it.data(Qt.ItemDataRole.UserRole) == FAV_NEW:
                fresh = self._fav_new_item()
                it.setIcon(fresh.icon())
                it.setData(Qt.ItemDataRole.ForegroundRole,
                           fresh.data(Qt.ItemDataRole.ForegroundRole))

    def _load_categories(self) -> None:
        # A row picked while the column is read again is the column's own
        # doing, never the person's (mw_mitt's _mitt_left_moved).
        self._cats_loading = getattr(self, "_cats_loading", 0) + 1
        try:
            self._load_categories_now()
        finally:
            self._cats_loading -= 1

    def _load_categories_now(self) -> None:
        self._smart_active = self._smart_origin = None
        self._load_gen += 1
        gen = self._load_gen
        # LIBRARY over Recordings' categories: there in Recordings alone,
        # while the home server's recordings are to be had (mw_rec_server).
        self._rec_side_libs_refresh()
        # And over Local files' folders, while the home server shares its
        # films and videos (mw_home_library).
        self._local_side_libs_refresh()
        # The Search page on screen follows the lists: the lock shut (Lock
        # now), a category hidden or locked - found again at once.
        self._search_rules_check()
        # Reset the category search: it only applies to the provider sections
        # that actually have categories (live/movies/series). Collapse the box
        # back to just its 🔍 toggle on every section switch.
        if hasattr(self, "cat_search"):
            cat_mode = self.mode in ("live", "vod", "series")
            # Category search where categories exist; a plain list filter in the
            # folder/list sections (Favorites, Watch Later, Watched, Recordings,
            # History, Local files) so the same 🔍 works everywhere, adapted
            # to each.
            show = cat_mode or self.mode in (
                "fav", "watchlist", "watched", "rec", "history", "local")
            self._cat_search_supported = show
            self._sync_cat_search_hint()
            self.cat_search.blockSignals(True)
            self.cat_search.clear()
            self.cat_search.blockSignals(False)
            self.cat_search.hide()
            self.cat_search_btn.blockSignals(True)
            self.cat_search_btn.setChecked(False)
            self.cat_search_btn.blockSignals(False)
            # Not on the collapsed icon rail (see _apply_sidebar_chrome).
            self.cat_search_btn.setVisible(
                show and not getattr(self, "_sidebar_collapsed", False))
        # A Local files search still walking a folder: not what is wanted now.
        self._local_cancel_walk()
        self.cat_list.clear()
        if self.mode == "live":
            # A pending filter must not put a previous source's channels back.
            self._variant_origin = None
            self.all_items = []
        self.list_model.set_items([], self.mode)
        if self.mode == "local":
            self._load_local_categories()
            return
        if self.mode == "radio":
            self._load_radio_categories()
            return
        if self.mode == "rec":
            # The library shown's categories - this computer's, or the
            # paired home server's (mw_rec_server: LIBRARY over them).
            self.cat_list.blockSignals(True)
            for label, data in self._rec_categories():
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, data)
                self.cat_list.addItem(item)
            self.cat_list.blockSignals(False)
            self._select_remembered_cat()
            return
        if self.mode == "history":
            self.cat_list.blockSignals(True)
            for label, data in [(tr("cat_all"), None),
                                (tr("fav_channels"), "live"),
                                (tr("nav_movies"), "movie"),
                                (tr("nav_series"), "series"),
                                (tr("nav_local"), "local"),
                                (tr("nav_radio"), "radio")]:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, data)
                self.cat_list.addItem(it)
            self.cat_list.blockSignals(False)
            self._select_remembered_cat()
            return
        if self.mode == "fav":
            # Split column: a Channels section (with its user-defined
            # groups + parental lock nested underneath), then flat
            # Movies and Series sections. The row data is a
            # (section, group) tuple - group is only meaningful for
            # channels.
            self.cat_list.blockSignals(True)
            all_row = QListWidgetItem(tr("cat_all"))
            all_row.setData(Qt.ItemDataRole.UserRole, ("all", None))
            self.cat_list.addItem(all_row)

            def add_fav_section(section: str, label: str, store) -> None:
                # A section header row (shows everything in the section) with
                # the user's folders nested underneath - one locked in any
                # store that holds it marked so while the lock is shut.
                head = QListWidgetItem(label)
                head.setData(Qt.ItemDataRole.UserRole, (section, None))
                self.cat_list.addItem(head)
                groups = store.custom_groups()          # in the person's order
                looks = self._fav_folder_looks(store, groups)
                for g in groups:
                    locked = g in shut
                    if locked and kids:
                        continue        # a kids profile: not there at all
                    self.cat_list.addItem(
                        self._fav_folder_item((section, g), g, looks[g], locked))

            kids = self._profile_kids()
            shut = self._fav_shut()
            add_fav_section("chan", tr("fav_channels"), self.favs)
            add_fav_section("movie", tr("fav_movies"), self.movie_favs)
            add_fav_section("series", tr("fav_series"), self.series_favs)
            # Stations and web streams only once there are some to show.
            if self.radio_favs.items(None, exclude_groups=shut):
                add_fav_section("radio", tr("fav_radio"), self.radio_favs)
            if self.web_favs.items(None, exclude_groups=shut):
                add_fav_section("web", tr("fav_web"), self.web_favs)
            if self.trakt.is_connected():
                trakt_row = QListWidgetItem(tr("watched_trakt"))
                trakt_row.setData(Qt.ItemDataRole.UserRole, ("trakt", None))
                self.cat_list.addItem(trakt_row)
            self.cat_list.blockSignals(False)
            self._select_remembered_cat()
            return
        if self.mode == "watchlist":
            # Watch Later has two sub-categories - Movies and Series -
            # mirroring the two Trakt watchlist endpoints. 'All' up
            # top shows both stacked, movies first.
            self.cat_list.blockSignals(True)
            for label, data in [
                    (tr("cat_all"), None),
                    (tr("nav_movies"), "movies"),
                    (tr("nav_series"), "series")]:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, data)
                self.cat_list.addItem(it)
            self.cat_list.blockSignals(False)
            self._select_remembered_cat()
            return
        if self.mode == "watched":
            # Split into Local and Trakt. The Trakt row (and the
            # combined 'All') only appear when connected - a user with
            # no Trakt account just sees their local list.
            self.cat_list.blockSignals(True)
            # Trakt, Simkl or both (mw_trakt): one row for what they say.
            accounts = self._accounts_name()
            connected = bool(accounts)
            rows = []
            if connected:
                rows.append((tr("cat_all"), None))
            rows.append((tr("watched_local"), "local"))
            if connected:
                rows.append((tr("watched_trakt") if accounts == "Trakt"
                             else accounts, "trakt"))
            for label, data in rows:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, data)
                self.cat_list.addItem(it)
            self.cat_list.blockSignals(False)
            self._select_remembered_cat()
            return
        self._show_busy(tr("status_loading_categories"))
        fn = {"live": self.client.live_categories,
              "vod": self.client.vod_categories,
              "series": self.client.series_categories}[self.mode]
        request_mode = self.mode

        def done(cats):
            if gen != self._load_gen or self.mode != request_mode:
                return
            self._hide_busy()
            # Only rows: a source that answers with something else (a
            # refused login's object) must not take the list down with it.
            self._raw_categories = [c for c in cats or [] if isinstance(c, dict)]
            if hasattr(self, "_kids_note_cats"):
                self._kids_note_cats(request_mode, self._raw_categories)
            if request_mode == "live":
                self._ms_live_note(self._raw_categories)
            self._search_index_cache.pop(request_mode, None)  # rebuild on search
            self.cat_list.blockSignals(True)
            self.cat_list.clear()
            # The app's own rows first, each with its drawn mark (none for
            # All) - every row's words begin on one line, and a hairline
            # under the last of them (ui/channel_list.OWN_ROLE): the ways to
            # see the whole source, then the person's favourites.
            all_item = QListWidgetItem(tr("cat_all"))
            all_item.setData(Qt.ItemDataRole.UserRole, None)
            all_item.setData(OWN_ROLE, True)
            self.cat_list.addItem(all_item)
            # Every source's channels in one list, with two sources or more
            # (mw_every_source) - right under this source's All.
            if self.mode == "live":
                every = self._xs_category_item()
                if every is not None:
                    self.cat_list.addItem(every)
            # A synthetic "Continue watching" category, shown when there are
            # partly-watched titles of this section's kind (movies under
            # Movies, episodes under Series).
            cont_kind = {"vod": "vod", "series": "episode"}.get(self.mode)
            if cont_kind and self._continue_items(cont_kind):
                self.cat_list.addItem(self._own_row(tr("cat_continue"), "__continue__", "resume"))
            # "Recently added" for TV, Movies and Series - the latest the
            # provider has published, newest first (not the demo's: nothing
            # of it was added by anyone).
            if self.mode in ("vod", "series", "live") \
                    and getattr(self.client, "lists_recent", True):
                self.cat_list.addItem(self._own_row(tr("cat_recent"), "__recent__", "sparkle"))
            # The channels whose provider keeps an archive (#88), once a list
            # read here had one.
            if self.mode == "live" and self.overrides.get("live", CATCHUP).get("seen"):
                self.cat_list.addItem(self._own_row(tr("cat_catchup"), CATCHUP, "replay"))
            # The series followed (mw_follow), with their news first.
            if self.mode == "series" and any(map(self.followed.title, self.followed.ids())):
                self.cat_list.addItem(self._own_row(tr("cat_following"), "__followed__", "bell"))
            # ★ Favourites of this kind and its folders, in the person's
            # order and with their icons (mw_fav_folders).
            for fav_row in self._fav_cat_items():
                self.cat_list.addItem(fav_row)
            kids = self._profile_kids()      # once: a profile is read from the settings
            # The provider's categories in the order chosen (#72): the
            # app's own rows above stay where they are.
            for c in self._ordered_categories(self._raw_categories, request_mode):
                it = self._category_row(c, kids)
                if it is not None:
                    self.cat_list.addItem(it)
            self.cat_list.blockSignals(False)
            # Normally land on the first real category, but if a reload was
            # asked to keep the current one (e.g. after Manage categories),
            # reselect that category so the list doesn't jump to the top.
            keep = self._pending_cat_select
            self._pending_cat_select = _UNSET
            # Land on the first *real* category, skipping the synthetic ones
            # ("All" is row 0, then Recently added / Continue watching): those
            # aren't where a user expects to arrive after switching a mode, and
            # landing on "Recently added" for TV looked like the app forgot the
            # previous category.
            row = 0
            for i in range(self.cat_list.count()):
                d = self.cat_list.item(i).data(Qt.ItemDataRole.UserRole)
                if d is None or (isinstance(d, str) and d.startswith("__")):
                    continue
                row = i
                break
            # ...unless this section has been visited before, in which case
            # come back to the category that was open. The explicit overrides
            # below (a jump to what's playing, a reload asked to keep the
            # current category, a series drill-in) still win over it.
            row = self._remembered_cat_row(row)
            # A pending "jump to now playing" wants every item visible, so land
            # on the "All" row (0) rather than the first category - unless we
            # know the target's category (e.g. tuning from the EPG guide), in
            # which case land there so the sidebar reflects where the channel
            # lives (it still contains the channel, so the jump selects it).
            if getattr(self, "_pending_jump_key", None) is not None:
                row = 0
                cat = getattr(self, "_pending_jump_cat", None)
                if cat is not None:
                    for i in range(self.cat_list.count()):
                        d = self.cat_list.item(i).data(
                            Qt.ItemDataRole.UserRole)
                        # str() both sides: int vs str category ids.
                        if d is not None and str(d) == str(cat):
                            row = i
                            break
                    self._pending_jump_cat = None
            if keep is not _UNSET:
                for i in range(self.cat_list.count()):
                    if self.cat_list.item(i).data(
                            Qt.ItemDataRole.UserRole) == keep:
                        row = i
                        break
            self.cat_list.setCurrentRow(row)
            # What a whole list read before said of rows of no category,
            # kept with the source's category settings (#62).
            self._no_category_note(request_mode)

        def fail(msg):
            if gen != self._load_gen:
                return
            self._error(msg)

        run_async(self.pool, fn, done, fail)

    def _category_row(self, c: dict, kids: bool | None = None) -> QListWidgetItem | None:
        """A provider category's row in the column, as the person set it up
        (name, icon, colours, the lock's mark) - None for one not listed
        here: hidden, or for a kids profile one named for adults, one a
        grown-up did not choose, one locked, Uncategorized (mw_profiles: a
        kids profile sees only what the parental lock leaves open, and is
        never asked for the PIN of the rest)."""
        from ..core.profiles import adult_category
        cid = c.get("category_id")
        if self.overrides.is_hidden(self.mode, cid):
            return None
        name = self.overrides.display_name(self.mode, cid, c.get("category_name", "?"))
        if kids is None:
            kids = self._profile_kids()
        cat_ok = getattr(self, "_kids_cat_ok", None)
        # Nothing for adults - and with "Only what a grown-up allows", only
        # what one chose (mw_profiles).
        if kids and (adult_category(name, c.get("category_name"))
                     or (callable(cat_ok)
                         and not cat_ok(self.mode, cid, name, c.get("category_name")))):
            return None
        if self.overrides.is_locked(self.mode, cid) and not self.parental.session_unlocked:
            if kids:
                return None
            name += "  " + tr("cat_locked_suffix")
        ovr = self.overrides.get(self.mode, cid)
        icon = ovr.get("icon", "")
        if icon:
            name = f"{icon}  {name}"
        it = QListWidgetItem(name)
        it.setData(Qt.ItemDataRole.UserRole, cid)
        color = ovr.get("color", "")
        if color:
            it.setForeground(QColor(color))
        bgcolor = ovr.get("bgcolor", "")
        if bgcolor:
            it.setBackground(QColor(bgcolor))
        return it

    def _no_category_note(self, mode: str) -> None:
        """What the source in use's whole list of *mode* said of rows of no
        category when last read (its client's ``no_category_found``, #62),
        kept with its category settings as seen - so Uncategorized is listed
        from the next start on, and goes once the provider gives every row a
        category - and, there now, put at the column's end at once. Nothing
        while it is hidden: its rows were not in the list read."""
        found_of = getattr(getattr(self, "client", None), "no_category_found", None)
        found = found_of(mode) if callable(found_of) else None
        if found is None or mode not in ("live", "vod", "series"):
            return
        none = source_load.NO_CATEGORY
        if self.overrides.is_hidden(mode, none):
            return
        if bool(self.overrides.get(mode, none).get("seen")) != found:
            self.overrides.update(mode, none, seen=found)
        if found and self.mode == mode:
            self._no_category_show()

    def _catchup_note(self, rows: list, whole: bool) -> None:
        """Whether the source in use has channels with catch-up, as a list
        just read of it says, kept with its category settings (``seen``) as
        Uncategorized is: With catch-up is a row of its own from then on and
        put there now. Only the *whole* list says there is none."""
        found = any(self._ts_provider_flagged(r) for r in rows if isinstance(r, dict))
        if not (found or whole):
            return
        if bool(self.overrides.get("live", CATCHUP).get("seen")) != found:
            self.overrides.update("live", CATCHUP, seen=found)
        if not found or self.mode != "live" or getattr(self, "_raw_categories", None) is None or (
                getattr(self, "cat_search", None) is not None
                and self.cat_search.isVisible() and self.cat_search.text().strip()):
            return
        cl = self.cat_list
        if any(cl.item(i).data(Qt.ItemDataRole.UserRole) == CATCHUP for i in range(cl.count())):
            return
        at = next((i for i in range(cl.count()) if cl.item(i).data(
            Qt.ItemDataRole.UserRole) not in (None, XS_CATEGORY, "__recent__")), cl.count())
        if not at:
            return              # a column not filled yet: it comes with the rest
        cl.blockSignals(True)
        try:
            cl.insertItem(at, self._own_row(tr("cat_catchup"), CATCHUP, "replay"))
        finally:
            cl.blockSignals(False)
        self._apply_cat_solo()

    def _no_category_show(self) -> None:
        """Uncategorized put at the end of the column of categories shown,
        unless it is there, hidden or not for this profile - never while
        the column shows a search's results."""
        if getattr(self, "cat_search", None) is not None \
                and self.cat_search.isVisible() and self.cat_search.text().strip():
            return
        none = source_load.NO_CATEGORY
        for i in range(self.cat_list.count()):
            if self.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == none:
                return
        raw = getattr(self, "_raw_categories", None)
        if raw is None:
            return
        cat = next((c for c in raw if c.get("category_id") == none), None)
        if cat is None:
            cat = {"category_id": none, "category_name": tr("cat_uncategorized")}
            raw.append(cat)
        it = self._category_row(cat)
        if it is None:
            return
        self.cat_list.blockSignals(True)
        try:
            self.cat_list.addItem(it)
        finally:
            self.cat_list.blockSignals(False)

    def _category_entered(self, item) -> None:
        """Enter on a category: what a click on it does - the "+ Add folder"
        row's picker, "+ Add a network share…"'s window, and a category's
        own click (the Guide following it, a series' page or the Search page
        giving way to its list)."""
        if item is None:
            return
        if self.mode == "local" and item.data(Qt.ItemDataRole.UserRole) in ADD_ROWS:
            self._local_add_row(item.data(Qt.ItemDataRole.UserRole))
            return
        if item.data(Qt.ItemDataRole.UserRole) == FAV_NEW:
            self._fav_new_folder_here()
            return
        for clicked in (self._guide_category_clicked, self._sp_category_clicked,
                        self._search_category_clicked):
            clicked(item)

    def _category_changed(self, cur, _prev=None) -> None:
        if not cur:
            return
        # When: a double click right after it is the one that picked it
        # (mw_guide's _guide_category_double_clicked).
        self._cat_changed_at = time.monotonic()
        cat = cur.data(Qt.ItemDataRole.UserRole)
        if self.mode == "local" and cat in ADD_ROWS:
            # The "+ Add folder" and "+ Add a network share…" rows are
            # buttons, not categories: a click opens the picker or the
            # shares' window (each rebuilds the list and selects the new
            # folder). The keyboard only comes to rest on them - Tab into
            # the list, the arrows - and Enter opens them (_category_entered):
            # a window thrown up by a key that only moved was a trap.
            if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
                self._local_add_row(cat)
            return
        if cat == FAV_NEW:
            # "+ New folder…" under ★ Favourites, the same kind of button: a
            # click asks for the name once the click is over, Enter too
            # (_category_entered); the keyboard only comes to rest on it.
            if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
                QTimer.singleShot(0, self._fav_new_folder_here)
            return
        locked = False
        if cat is not None:
            if self.mode == "fav":
                # cat is a (section, group) tuple: a named folder of any
                # kind, locked in any store that holds it (_fav_locks).
                _section, group = cat
                locked = group is not None and group in self._fav_locks()
            elif self.mode in ("live", "vod", "series"):
                locked = (self._fav_cat_locked(cat) if fav_cat_group(cat) is not None
                          else self.overrides.is_locked(self.mode, cat))
        if locked and not self.parental.session_unlocked:
            if not self._request_unlock():
                self.cat_list.blockSignals(True)
                self.cat_list.setCurrentRow(0)
                self.cat_list.blockSignals(False)
                # What row 0 holds: in Favorites that is "All", and None
                # there loaded the channels only, under an "All" highlight.
                first = self.cat_list.item(0)
                self._load_items(first.data(Qt.ItemDataRole.UserRole)
                                 if first else None)
                return
            # Opened with the PIN: the column read again lands on it.
            self._last_cat[self.mode] = cat
            self._load_categories()
            follow = getattr(self, "_mitt_left_unlocked", None)
            if callable(follow):
                follow(cat)             # Home's page shows it (mw_mitt)
            return
        if self.series_ctx:
            log.info("category changed while inside a series - leaving the "
                     "episode list (cat=%r)", cat)
        if self._series_page_showing() and self.cat_list.hasFocus():
            # Arrowed through the sidebar's categories: their list, in the
            # series page's place (a click does the same, _sp_category_clicked).
            self._sp_category_clicked()
        if self._search_page_showing() and self.cat_list.hasFocus():
            self._search_category_clicked()
        self.series_ctx = None
        self.back_btn.hide()
        self._update_sync_btn()
        # Remember where we are in this section, so coming back lands here
        # (see _remembered_cat_row).
        self._last_cat[self.mode] = cat
        self._load_items(cat)
        # In "solo" mode keep only the now-active category visible in the list.
        self._apply_cat_solo()
        moved = getattr(self, "_mitt_left_moved", None)
        if callable(moved):
            moved(cat)                  # on Home, the page follows the keyboard (mw_mitt)

    def _own_source_rows(self, rows: list[dict]) -> list[dict]:
        """Watch later's and the watched titles' rows for the source in use:
        another source's carries no id of its own here - played, the same
        id is some other film at this one. It is kept as ``_sid``, so the
        row can be taken off the list."""
        here = self.watched.is_here
        return [r if here(r) else {**{k: v for k, v in r.items()
                                      if k not in ("stream_id", "series_id")},
                                   "_sid": r.get("stream_id", r.get("series_id")),
                                   "_trakt_only": True} for r in rows]

    def _is_combined_view(self, category_id) -> bool:
        """The combined views that stack several kinds together: grouped under
        headers in list mode, or a flat poster wall in grid mode. They must be
        rebuilt (not just re-filtered) when the grid setting changes."""
        if self.mode == "fav":
            return category_id in (("all", None), ("trakt", None))
        if self.mode == "watchlist":
            return category_id is None
        if self.mode == "watched":
            return True
        if self.mode == "history":
            return category_id is None
        if self.mode == "rec":
            return category_id not in ("__jobs__", "__upcoming__")
        return False

    def _load_items(self, category_id) -> None:
        # Apply the right layout up front and deterministically: grouped
        # overviews are always a headed list, every other view honours the
        # user's grid/list choice. Doing it here (not via a sticky flag) fixes
        # the grid setting being "forgotten" when hopping between categories.
        if getattr(self, "_current_cat", None) != category_id:
            self._smart_active = None
        self._current_cat = category_id
        # Another list begins at its top; the same one read again keeps its
        # place (_on_list_populated).
        if getattr(self, "_list_place_of", None) != (self.mode, category_id):
            self._list_place_of = (self.mode, category_id)
            self._list_from_top = True
        # Each pick its own: a list still on its way for an earlier pick is
        # not put in over this one's (_stale_items).
        self._items_gen = getattr(self, "_items_gen", 0) + 1
        sync = getattr(self, "_fav_edit_tool_sync", None)
        if callable(sync):
            sync()                       # the headers' Edit folder (mw_fav_folders)
        self._sync_sort_box()            # show THIS category's sort order
        self._apply_list_layout()   # honour the user's grid/list choice
        if self.mode == "radio":
            self._load_radio_items(category_id)
            return
        if self.mode == "local":
            # Coming back from another section lands where the user left
            # off - the folder they were browsing, or the series they had
            # open. Only a genuinely new category selection starts at the
            # root of it.
            if self._local_restore_place():
                return
            self._local_ctx = None
            self._local_series = None
            self._local_nav_stack = []
            self.back_btn.hide()
            self._load_local_items(category_id)
            self._local_remember_place()
            return
        if self.mode == "rec":
            if self._rec_server_shown():
                self._rec_srv_load_items(category_id)   # the home server's (mw_rec_server)
                return
            if category_id == "__jobs__":
                self.all_items = [self._job_item(j)
                                  for j in reversed(self.rec.jobs)]
                self._apply_filter()
                return
            if category_id == "__upcoming__":
                self.all_items = [
                    self._job_item(j) for j in reversed(self.rec.jobs)
                    if j["status"] == "scheduled"]
                self._apply_filter()
                return
            files = self._rec_disk(category_id)[0]
            if category_id is None:
                self._rec_own_n = len(files)    # LIBRARY's count (mw_rec_server)
                self._rec_side_libs_refresh()
            self._load_recordings_grouped(files, show_pending=category_id is None)
            if self.rec.listing_waits():
                self._set_status(tr("status_loading_content"))   # a disk that sleeps
            return
        if self.mode == "fav":
            # category_id is a (section, group) tuple (or None as a
            # fallback, meaning all channels).
            section, group = category_id if category_id else ("chan", None)
            self._fav_section = section
            # A folder's colour cascades to all its favourites: resolve it once
            # here (all items in a selected folder share it) for item_tint.
            fstore = {"chan": self.favs, "movie": self.movie_favs,
                      "series": self.series_favs, "radio": self.radio_favs,
                      "web": self.web_favs}.get(section)
            gc = fstore.group_color(group) if (fstore and group) else {}
            self._fav_view_tint = (gc.get("color", "") or "",
                                   gc.get("bgcolor", "") or "")
            if section == "all":
                self._load_favorites_all()
                return
            # Every favourite of a kind leaves out a folder locked in any
            # store while the lock is shut, as the ★ rows and Home do
            # (``_fav_shut``); a folder opened is the PIN's to say.
            shut = self._fav_shut()
            if section == "movie":
                self.all_items = self.movie_favs.items(group, exclude_groups=shut)
            elif section == "radio":
                self.all_items = self._radio_fav_rows(group, exclude_groups=shut)
            elif section == "web":
                self.all_items = self._web_fav_rows(group, exclude_groups=shut)
            elif section == "series":
                self.all_items = self.series_favs.items(group, exclude_groups=shut)
            elif section == "trakt":
                # Favourites pulled from the Trakt 'dopeIPTV Favorites'
                # list - fetched over the network, so show an empty list
                # now and fill it in asynchronously.
                self.all_items = []
                self._apply_filter()
                self._load_trakt_favorites()
                return
            else:
                self.all_items = self.favs.items(group, exclude_groups=shut)
            self._apply_filter()
            return
        if self.mode == "history":
            self._history_subcat = category_id  # None / live / movie / series
            items = self._lock_filter(self.history.items())
            if category_id is not None:
                kinds = self._HISTORY_KINDS.get(category_id, set())
                self.all_items = [it for it in items
                                  if it.get("_kind") in kinds]
                self._apply_filter()
                return
            # 'All' - grouped by kind. Keep each row's original _kind for
            # playback/scrobble; only tag _ekind so the delegate paints the
            # right artwork (logo vs poster) per row.
            def sect(cat):
                ks = self._HISTORY_KINDS[cat]
                return self._sorted(self._search_filter(
                    [it for it in items if it.get("_kind") in ks]))
            grouped: list[dict] = []
            for hk, ek, rows in (
                    ("fav_channels", "fav", sect("live")),
                    ("fav_movies", "vod", sect("movie")),
                    ("fav_series", "series", sect("series")),
                    ("nav_local", "vod", sect("local")),
                    ("nav_radio", "radio", sect("radio"))):
                if rows:
                    grouped.append({"_header": tr(hk)})
                    grouped += [{**r, "_ekind": ek} for r in rows]
            self._render_rows(grouped, "history")
            return
        if self.mode == "watchlist":
            self._watchlist_subcat = category_id
            films, series = self._later_rows()
            movies = self._own_source_rows([{**m, "_kind": "vod"} for m in films])
            shows = self._own_source_rows([{**s, "_kind": "series"} for s in series])
            if category_id == "movies":
                self.all_items = movies
                self._apply_filter()
                return
            if category_id == "series":
                self.all_items = shows
                self._apply_filter()
                return
            # 'All' - Movies and Series stacked under headers.
            self._show_grouped(
                [("fav_movies", "vod", "vod", self._search_filter(movies)),
                 ("fav_series", "series", "series", self._search_filter(shows))],
                "watchlist")
            return
        if self.mode == "watched":
            self._watched_subcat = category_id
            local = self._own_source_rows(self.watched.local_watched_items())
            if category_id == "local":
                items = local
            elif category_id == "trakt":
                items = self._trakt_watched_items()
            else:
                items = self._merge_watched(
                    local, self._trakt_watched_items())
            movies = self._search_filter(
                [it for it in items
                 if it.get("_kind") not in ("series", "episode")])
            series = self._search_filter(
                [it for it in items
                 if it.get("_kind") in ("series", "episode")])
            self._show_grouped(
                [("fav_movies", "vod", "vod", movies),
                 ("fav_series", "series", "series", series)],
                "watched")
            return
        if fav_cat_group(category_id) is not None and self.mode in ("live", "vod", "series"):
            # ★ Favourites of this kind, or one of its folders - from the
            # favourites kept (no network fetch).
            self.all_items = self._fav_cat_rows(category_id)
            if self.mode in ("vod", "series"):
                self._smart_origin = (folder_origin(self), id(self.all_items))
            self._apply_filter()
            return
        if category_id == XS_CATEGORY and self.mode == "live":
            # Every source's channels in one list (mw_every_source): each
            # source's lists read off the window's thread, once a session.
            self._xs_load()
            return
        if category_id == "__continue__" and self.mode in ("vod", "series"):
            # Synthetic category: partly-watched titles of this section's kind
            # (movies under Movies, episodes under Series), from the resume
            # store (no network fetch).
            kind = "vod" if self.mode == "vod" else "episode"
            self.all_items = self._continue_items(kind)
            self._apply_filter()
            return
        if category_id == "__followed__" and self.mode == "series":
            # Synthetic category: the series followed, the ones with new
            # episodes first - from the follow store's snapshots (no network
            # fetch); what is hidden, locked or not for this profile left out.
            store = self.followed
            shown = self._followed_filter()
            # One synced from another device waits for its name.
            rows = [store.snapshot(sid) for sid in store.ids() if store.title(sid)]
            rows = [r for r in rows if r.get("series_id") is not None and shown(r)]
            rows.sort(key=lambda r: not store.new_ids(r.get("series_id")))
            self.all_items = rows
            self._apply_filter()
            return
        if category_id == "__recent__" and self.mode in ("vod", "series",
                                                          "live"):
            # Synthetic category: every title sorted by the provider's
            # publish/update time, newest first (capped so a huge library
            # doesn't lag the list).
            rmode = self.mode
            rgen = self._load_gen
            skey = "last_modified" if rmode == "series" else "added"
            rfetch = {"vod": self.client.vod_streams,
                      "series": self.client.series_list,
                      "live": self.client.live_streams}[rmode]
            # Short cache: re-opening "Recently added" refetched the entire
            # library every time (slow on a big provider). Serve a recent
            # result straight away instead.
            # Only while what it leaves out is what the lists leave out now:
            # rows read with the lock open were shown after it was shut.
            cache = getattr(self, "_recent_cache", {}).get(rmode)
            if (cache and time.time() - cache[0] < 300
                    and cache[2] == self.overrides.excluded_ids(
                        rmode, include_locked=not self.parental.session_unlocked)):
                self.all_items = cache[1]
                self._apply_filter()
                return
            self._show_busy(tr("status_loading_recent"))
            rigen = self._items_gen
            self._busy_items_gen = rigen

            def recent_done(items):
                if rgen != self._load_gen or self.mode != rmode:
                    return
                if self._stale_items(rigen):
                    return
                self._hide_busy()
                items = items or []
                excluded = self.overrides.excluded_ids(
                    rmode, include_locked=not self.parental.session_unlocked)
                if excluded:
                    items = [it for it in items
                             if str(it.get("category_id")) not in excluded]

                def _added(it):
                    try:
                        return int(it.get(skey) or 0)
                    except (TypeError, ValueError):
                        return 0
                self.all_items = sorted(
                    items, key=_added, reverse=True)[:200]
                if not hasattr(self, "_recent_cache"):
                    self._recent_cache = {}
                self._recent_cache[rmode] = (time.time(), self.all_items, excluded)
                self._apply_filter()
                self._no_category_note(rmode)

            def recent_fail(msg):
                if rgen != self._load_gen or self._stale_items(rigen):
                    return
                self._hide_busy()
                self._error(msg)

            run_async(self.pool, lambda: rfetch(None),
                      recent_done, recent_fail)
            return
        self._show_busy(self._loading_message())
        fn = {"live": self.client.live_streams,
              "vod": self.client.vod_streams,
              "series": self.client.series_list}[self.mode]
        mode = self.mode
        gen = self._load_gen
        igen = self._items_gen
        self._busy_items_gen = igen
        if mode == "live":
            from .mw_variants import origin
            request = origin(self)
        else:
            folders = folder_origin(self)

        def done(items):
            if gen != self._load_gen or self.mode != mode:
                return
            if self._stale_items(igen):
                return
            self._hide_busy()
            items = items or []
            if category_id in (None, CATCHUP):
                excluded = self.overrides.excluded_ids(
                    mode,
                    include_locked=not self.parental.session_unlocked)
                if excluded:
                    items = [it for it in items
                             if str(it.get("category_id")) not in excluded]
            if mode == "live":
                if request != origin(self):
                    return
                self._catchup_note(items, category_id in (None, CATCHUP))
                if category_id == CATCHUP:
                    items = [it for it in items if self._ts_provider_flagged(it)]
                self._variant_origin = (request, id(items))
            else:
                self._smart_origin = (folders, id(items))
            self.all_items = items
            self._apply_filter()
            if category_id is None:
                self._no_category_note(mode)
            if self.mode == "live":
                self._ensure_xmltv_loaded()
                # The source's channels read again: the guide kept to them.
                self._guide_keep_channels()

        def fail(msg):
            if gen != self._load_gen or self._stale_items(igen):
                return
            self._error(msg)

        # With catch-up is picked out of the whole list.
        run_async(self.pool, lambda: fn(None if category_id == CATCHUP else category_id), done, fail)

    def _stale_items(self, igen: int) -> bool:
        """Whether the list loaded for pick *igen* came after another pick
        (the list it would replace is that one's) - then its busy word goes
        if no newer load took it over."""
        if igen == getattr(self, "_items_gen", igen):
            return False
        if getattr(self, "_busy_items_gen", None) == igen:
            self._hide_busy()
        return True

    # -- grouped, headed "All / combined" views ------------------------------

    def _search_filter(self, items: list) -> list:
        """Filter items by the current search text (_filter_keep)."""
        text = self.search.text().lower().strip()
        if not text:
            return items
        keep = self._filter_keep(text)
        return [it for it in items if keep(it)]

    def _filter_keep(self, text: str):
        """Whether a row of the current list answers *text*: its name, and a
        channel also by the programme it sends now, as its row shows it (the
        guide in memory; nothing is fetched)."""
        name = self._display_name_fn()
        if self._content_kind() not in ("live", "fav"):
            return lambda it: text in name(it).lower()
        ask, kept = self._titles_now()

        def keep(it: dict) -> bool:
            if text in name(it).lower():
                return True
            got = kept.get(id(it))
            return text in (got[0] if got is not None else ask(it))
        return keep

    def _titles_now(self):
        """A channel's programme now, in small letters ("" without one): the
        function that asks its guide, and what has been asked this minute, a
        row's own number to its title - so each letter typed, and a list
        without a guide, asks for no channel twice. Forgotten as a guide
        comes in (mw_place_tv, mw_every_source)."""
        main = getattr(self, "xmltv", None)
        guide_of = getattr(self, "_guide_for_row", None)
        ready = main is not None and (not hasattr(main, "is_loaded") or bool(main.is_loaded()))
        at = (int(time.time() // 60), id(main), ready)
        was, kept = getattr(self, "_titles_kept", None) or (at, {})
        if was != at:
            kept = {}
        self._titles_kept = (at, kept)
        loaded: dict[int, bool] = {}

        def ask(it: dict) -> str:
            guide = None if it.get("_header") else guide_of(it) if guide_of is not None else main
            title = ""
            if guide is not None:
                if id(guide) not in loaded:
                    loaded[id(guide)] = bool(guide.is_loaded()) if hasattr(guide, "is_loaded") else True
                nn = guide_now_next(guide, it) if loaded[id(guide)] else None
                title = nn.title.lower() if nn is not None else ""
            # The row is kept with it: its number is nobody else's meanwhile.
            kept[id(it)] = (title, it)
            return title
        return ask, kept

    def _grouped(self, sections: list) -> list:
        """Build a headed list from ordered (header_key, ekind, kind, items)
        sections, tagging each row with _ekind (delegate art/badges) and _kind
        (playback routing). Empty sections are skipped. Shared by the combined
        Favorites / Watch Later / Watched / History views."""
        out: list[dict] = []
        for header_key, ekind, kind, items in sections:
            if items:
                out.append({"_header": tr(header_key)})
                out += [{**it, "_ekind": ekind, "_kind": kind}
                        for it in self._sorted(items)]
        return out

    def _grid_on(self) -> bool:
        return self.settings.value("view_grid", "false") == "true"

    def _render_rows(self, rows: list, model_kind: str,
                     empty_msg: str | None = None) -> None:
        """Populate the model from a headed row list.

        In list mode the section headers are kept as full-width rows. In grid
        mode they are dropped: Qt's icon grid gives every cell a uniform size,
        so a header can't cleanly span a row without either wrecking the poster
        column alignment or leaving a tall, ragged gap. Grid mode is therefore
        a clean, uniform poster wall (sections stay grouped in order, just
        without the labels); the section labels live in list mode."""
        n = sum(1 for r in rows if not r.get("_header"))
        # (Recordings keep theirs: the place shows them over its grid too.)
        if self._grid_on() and model_kind != "rec":
            rows = [r for r in rows if not r.get("_header")]
        self.all_items = rows
        self.list_model.set_items(rows, model_kind)
        self._set_list_status(self._count_text(model_kind, n) if n
                              else (empty_msg or self._count_text(model_kind, 0)))
        if getattr(self, "_pending_jump_key", None) is not None:
            # A jump to what plays (Recordings is built here, not through
            # _apply_filter): its row picked once it is in.
            if self._try_select_key(self._pending_jump_key):
                self._pending_jump_key = None
                return
        # On the very first populated list, select the first playable row (not a
        # section header) so the detail pane shows something straight away -
        # selecting only, never auto-playing.
        if n and not getattr(self, "_did_initial_select", False):
            for row in range(self.list_model.rowCount()):
                item = self.list_model.item_at(row)
                if item and not item.get("_header"):
                    self._did_initial_select = True
                    self.listw.setCurrentIndex(self.list_model.index(row))
                    break

    def _show_grouped(self, sections: list, model_kind: str,
                      empty_msg: str | None = None) -> None:
        """Render a combined view from ordered sections - grouped under
        headers in list mode, a flat poster wall in grid mode."""
        self._render_rows(self._grouped(sections), model_kind, empty_msg)

    def _load_recordings_grouped(self, files: list, show_pending: bool = False,
                                 path_of: Any = None, length: Any = None) -> None:
        """Recordings in the order picked (core/rec_view.arrange): the
        newest first by default, under their days - today, yesterday,
        earlier this week, last week, then by month -, else the oldest
        first, by name, under their channels, the longest or the largest
        first; Unwatched only leaves out what this profile watched. Rows
        keep their recording nature (no _ekind/_kind retag) so they still
        play via the rec path. *path_of* and *length*: how a row is named
        to its watched mark and its length - the home server's by its key
        (mw_rec_server)."""
        import datetime
        from ..core import rec_view
        marks = self._rec_watched()
        more = {"path_of": path_of} if path_of is not None else {}
        groups = rec_view.arrange(
            self._search_filter(files), rec_view.order_of(self.settings),
            datetime.datetime.now(), self._mitt_week_start(),
            length=length if length is not None else self._rec_length,
            watched=marks.has, only_unwatched=rec_view.unwatched_only(self.settings), **more)
        grouped: list[dict] = []
        # Surface the pending recordings (recording now + scheduled) at the very
        # top of the default "All recordings" view, soonest first, so upcoming
        # recordings are visible and manageable (right-click → edit / cancel)
        # the moment the Recordings section opens - not hidden behind a
        # sub-category. Only on the All view; a specific folder shows its files.
        if show_pending:
            pending = sorted(
                (j for j in self.rec.jobs
                 if j["status"] in ("recording", "scheduled")),
                key=lambda j: j.get("start") or 0)
            if pending:
                grouped.append({"_header": tr("rec_upcoming"), "_pending": True})
                grouped += [self._job_item(j) for j in pending]
        for key, rows in groups:
            if key is not None:
                grouped.append({"_header": self._rec_group_title(key)})
            grouped += rows
        self._render_rows(grouped, "rec")

    def _load_favorites_all(self) -> None:
        """Show every favorite at once - channels, movies, series, stations
        and web streams - grouped under section headers, so opening
        Favorites shows every kind immediately instead of just Channels;
        none of a folder locked in any store while the lock is shut
        (``_fav_shut``), as the ★ rows and Home leave them out."""
        exclude = self._fav_shut()
        # A kind the source does not load shows nowhere (core/source_load.py).
        off = self._load_off()
        chans = [] if source_load.LIVE in off else self._search_filter(
            self.favs.items(None, exclude_groups=exclude))
        movies = [] if source_load.VOD in off else self._search_filter(
            self.movie_favs.items(None, exclude_groups=exclude))
        series = [] if source_load.SERIES in off else self._search_filter(
            self.series_favs.items(None, exclude_groups=exclude))
        radio = self._search_filter(self._radio_fav_rows(exclude_groups=exclude))
        web = self._search_filter(self._web_fav_rows(exclude_groups=exclude))
        self._show_grouped(
            [("fav_channels", "fav", "live", chans),
             ("fav_movies", "vod", "vod", movies),
             ("fav_series", "series", "series", series),
             ("fav_radio", "radio", "radio", radio),
             ("fav_web", "web", "web", web)],
            "fav", tr("fav_empty_all"))

    def _apply_list_layout(self) -> None:
        """Set the middle pane layout from the user's grid/list choice: a plain
        top-to-bottom list, or a uniform, justified poster grid. Combined views
        (favorites, watched, history, ...) use the very same grid - they just
        drop their section headers there (see _render_rows)."""
        from PyQt6.QtWidgets import QListView
        grid = self._grid_on()
        self.delegate.set_grid(grid)
        if not grid:
            self.listw.setViewMode(QListView.ViewMode.ListMode)
            self.listw.setFlow(QListView.Flow.TopToBottom)
            self.listw.setWrapping(False)
            self.listw.set_grid_cell(None)
            self.listw.setGridSize(QSize())
        else:
            self.listw.setViewMode(QListView.ViewMode.IconMode)
            self.listw.setFlow(QListView.Flow.LeftToRight)
            self.listw.setWrapping(True)
            self.listw.setResizeMode(QListView.ResizeMode.Adjust)
            self.listw.set_grid_cell(self.delegate.grid_size())
        # The TV place's header follows a grid or rows (mw_place_tv).
        sync = getattr(self, "_place_tv_sync", None)
        if sync is not None:
            sync()

    # -- list and filtering --------------------------------------------------------

    def _count_text(self, kind: str, n: int) -> str:
        """"123 channels" for the status row, for each kind of list."""
        if kind in ("rec", "local") and getattr(self, "mode", "") == "local":
            if self._hs_lib_here():     # the paired server's library (mw_home_library)
                return self._hs_lib_count(n)
            kind = "local"          # Local files' rows ride the recordings' kind
        key = _COUNT_KEYS.get(kind)
        if not key:
            return str(n)
        if n == 1 and kind in _ONE_KEYS:
            return tr(f"{key}_one", n=n)    # "1 channel", not "1 channels"
        return tr(key, n=n)

    # History left-category -> the stored _kind values it covers, for the
    # grouped view and the per-category delete.
    _HISTORY_KINDS = {
        "live": {"live"},
        "movie": {"movie", "vod"},
        "series": {"series", "episode"},
        "local": {"local"},
        "radio": {"radio"},
    }

    def _display_name_fn(self):
        """channel_display_name for the rows of the current list, as one
        function: the plain name when nothing here is renamed (most lists),
        so a search goes through 80,000 rows without a lookup for each."""
        mode = "episode" if self.series_ctx else self.mode
        if (mode in ("live", "vod", "series", "fav")
                and self.channel_ov.anything_renamed(
                    "live" if mode == "fav" else mode)):
            return self.channel_display_name
        return lambda it: it.get("name") or it.get("title") or "?"

    def channel_display_name(self, it) -> str:
        base = it.get("name") or it.get("title") or "?"
        mode = "episode" if self.series_ctx else self.mode
        if mode in ("live", "vod", "series", "fav"):
            key = self._item_key(it)
            if key is not None:
                ov_mode = "live" if mode == "fav" else mode
                return self.channel_ov.display_name(ov_mode, key, base)
        return base

    def item_tint(self, it, kind: str):
        """(text, background) hex colours for a list item. A colour set on a
        category is NOT inherited by its items - that only tints the category
        row itself. Items are tinted only by their own per-item colour, and in
        a favourites folder by the folder's colour."""
        if not it:
            return "", ""
        if self.mode == "fav":
            return getattr(self, "_fav_view_tint", ("", ""))
        mode = {"live": "live", "vod": "vod", "series": "series"}.get(kind)
        if mode is None:
            return "", ""
        key = self._item_key(it)
        if key is not None:
            iov = self.channel_ov.get(mode, key)
            return iov.get("color", "") or "", iov.get("bgcolor", "") or ""
        return "", ""

    def _try_select_key(self, key) -> bool:
        """Select + scroll to the row with this item key, if it's in the
        current list. The playing-item jump and the back-from-episodes landing
        (which targets the SERIES row, not what's playing) share this."""
        if key is None:
            return False
        preferred = getattr(self.list_model, "variant_preferred", {})
        grouped = str(key) in preferred
        key = preferred.get(str(key), key)
        for row in range(self.list_model.rowCount()):
            item = self.list_model.item_at(row)
            # str() both sides: providers mix int and str ids, and a key that
            # passed through JSON storage (resume/history) may come back as a
            # string while the freshly fetched list carries ints - an == on
            # raw values then never matches and the row is never selected.
            if (item and not item.get("_header")
                    and self._item_key(item) is not None
                    and str(self._item_key(item)) == str(key)):
                idx = self.list_model.index(row)
                self.listw.setCurrentIndex(idx)
                if grouped:
                    # Following a real variant must not preview the group's
                    # default instead, even when automatic preview is on.
                    self._preview_timer.stop()
                self.listw.scrollTo(
                    idx, QAbstractItemView.ScrollHint.PositionAtCenter)
                return True
        return False

    def _reveal_item_in_list(self, it, target: str) -> None:
        """Navigate the *target* mode's list to *it*'s own category and select
        it - used when playing from Home so the classic list behind the player
        reflects (and highlights) the item, in its category, whether or not we
        were already in that mode. Works for any mode (live channels, movies)."""
        self._pending_jump_key = self._item_key(it)
        self._pending_jump_cat = it.get("category_id")
        # Safety net only - long enough that a slow provider fetch of the
        # category's list still lands inside the window (2.5 s wasn't: the key
        # got cleared mid-load and the row was never selected).
        self._pending_jump_expires()
        if self.mode != target:
            self.switch_mode(target)   # done() honours the pending jump
            return
        if not self.cat_list.count():
            return
        row, cat = 0, self._pending_jump_cat
        if cat is not None:
            for i in range(self.cat_list.count()):
                d = self.cat_list.item(i).data(Qt.ItemDataRole.UserRole)
                # str() both sides: providers mix int and str category ids.
                if d is not None and str(d) == str(cat):
                    row = i
                    break
        self._pending_jump_cat = None
        if self.cat_list.currentRow() == row:
            self._apply_filter()   # same category: just (re)select the row
        else:
            self.cat_list.setCurrentRow(row)

    def _reveal_channel_in_list(self, it) -> None:
        """Reveal a live channel in the TV list (see _reveal_item_in_list)."""
        self._reveal_item_in_list(it, "live")

    def _visible_catalog(self, items, mode: str) -> list:
        """*items* from a provider-wide list (category None) with what the
        user hid or locked taken out, exactly as the category views do. Home,
        the guide and the searches read the whole catalogue directly, and
        showed a locked category's films to anyone who opened them there."""
        keep = self._catalog_filter(mode)
        return [it for it in (items or []) if keep(it)]

    def _catalog_filter(self, mode: str):
        """_visible_catalog's test for one row. Made here on the GUI thread,
        it can run on a worker: going through tens of thousands of films
        on the GUI thread held up the window, and the player with it."""
        excluded = self.overrides.excluded_ids(
            mode, include_locked=not self.parental.session_unlocked)
        hidden = self._channel_hidden
        # A kids profile: nothing for adults either (mw_profiles).
        kids = getattr(self, "_kids_keep", lambda _m: None)(mode)
        if kids is not None:
            return lambda it: (str(it.get("category_id")) not in excluded
                               and not hidden(it, mode) and kids(it))
        return lambda it: (str(it.get("category_id")) not in excluded
                           and not hidden(it, mode))

    def _followed_filter(self) -> Callable[[dict], bool]:
        """Whether a followed series (its snapshot) may be shown or named
        now - in the Followed list, a new episode's note, the Series pill,
        Home: not one hidden, locked while the lock is shut, or not for this
        profile. One whose category is not known waits while any is shut."""
        keep, shut = self._catalog_filter("series"), self._lock_shut().get("series")
        return lambda r: keep(r) and not (shut and r.get("category_id") in (None, ""))

    # -- the parental lock on what the stores kept ---------------------------------

    def _lock_shut(self) -> dict[str, frozenset[str]]:
        """Per mode, the source in use's categories that are locked while the
        lock is shut (a kids profile's always); none while it is open."""
        kids = getattr(self, "_profile_kids", lambda: False)()
        if self.parental.session_unlocked and not kids:
            return {}
        out = {}
        for mode in ("live", "vod", "series"):
            ids = self.overrides.locked_ids(mode)
            if ids:
                out[mode] = ids
        return out

    def _lock_may(self, kind: str, item: Any, key: Any = None,
                  source: dict | None = None) -> bool:
        """The parental lock's door before anything plays or records: True
        when *item* is of no category locked now, or the PIN was given. The
        lists leave its rows out, but what was shown before the lock shut -
        the column beside them, a menu left open - still names one. What
        plays already goes on: its reconnect asks nothing. *source*: another
        source's playlist, for its row."""
        if kind not in ("live", "movie", "episode") or not isinstance(item, dict):
            return True
        if (key is not None and getattr(self, "_playing_group", None)
                and key == getattr(self, "_playing_key", None)):
            return True
        parental = getattr(self, "parental", None)
        if parental is None or getattr(self, "overrides", None) is None:
            return True
        if source is None and getattr(self, "_failover_row_for", lambda _k: None)(key) is not None:
            source = self._failover_source or {}
        if source is None:
            origin = playing_source.of(self, item)
            source = origin.playlist if origin is not None else None
        other = source is not None
        if source is not None:
            shut = self._mitt_shut(str(source.get("id") or ""),
                                   parental.session_unlocked)
        else:
            shut = self._lock_shut()
        if not shut:
            return True
        row = {**item, "_kind": kind}
        if kind == "movie" and item.get("_kind") == "live":
            row["_kind"] = "live"       # a film in a playlist of channels: a channel's category
        if kind == "episode" and isinstance(getattr(self, "series_ctx", None), dict):
            row.setdefault("_series_ctx", self.series_ctx)
        if not lock_hides(row, shut, {} if other else self._lock_known()):
            return True
        ask = getattr(self, "_phone_ask_hook", None)
        if ask is not None:
            ask.note(tr("parental_enter_pin"))      # nobody is at this screen
            return False
        return bool(self._request_unlock())

    def _lock_filter(self, rows) -> list:
        """*rows* the stores kept of the source in use - History's, Continue
        watching's - as the lists may show them: none of a category locked
        while the lock is shut. A row that does not say its category (History
        kept none for a channel or a film before) is held back until the
        source's catalogue said it - read meanwhile on the pool, and shown
        then (_lock_learn). With nothing locked, or the lock open, all. None
        either of a kind the source does not load (core/source_load.py)."""
        off = self._load_off()
        rows = [r for r in (rows or []) if source_load.row_shown(r, off)]
        shut = self._lock_shut()
        if not shut:
            return rows
        found = self._lock_known()
        out, wanted = [], {}
        for r in rows:
            hides = lock_hides(r, shut, found)
            if hides is None:
                place = kept_place(r)
                if place is not None:
                    wanted.setdefault(place[0], set()).add(place[2])
                self._lock_held = True
            elif not hides:
                out.append(r)
        if wanted:
            self._lock_learn(wanted)
        return out

    def _later_rows(self) -> tuple[list[dict], list[dict]]:
        """Watch later's films and series as they may be shown: the source
        in use's as ``_lock_filter`` has its kept rows, another source's by
        that source's own locked categories - one kept without its category
        left out while its kind has a locked one."""
        wl = self.watchlist
        kids = getattr(self, "_profile_kids", lambda: False)()
        unlocked = self.parental.session_unlocked and not kids
        shut_of: dict[str, dict] = {}

        def kept(rows, kind: str) -> list[dict]:
            tagged = [{**r, "_kind": kind} for r in rows]
            here = {id(t) for t in self._lock_filter([t for t in tagged if wl.is_here(t)])}
            out = []
            for r, t in zip(rows, tagged, strict=True):
                if wl.is_here(t):
                    ok = id(t) in here
                else:
                    pid = str(t["_source"])
                    if pid not in shut_of:
                        shut_of[pid] = self._mitt_shut(pid, unlocked)
                    ok = not shut_of[pid] or lock_hides(t, shut_of[pid]) is False
                if ok:
                    out.append(r)
            return out
        return kept(wl.movies, "vod"), kept(wl.shows, "series")

    def _load_off(self) -> frozenset[str]:
        """The kinds the source in use does not load (core/source_load.py),
        as its client was made."""
        off = getattr(getattr(self, "client", None), "load_off", None)
        return off if isinstance(off, frozenset) else frozenset()

    def _lock_known(self) -> dict[str, dict[str, str]]:
        """Per mode, what the source in use's catalogue said of the rows
        _lock_filter held back: their id -> category ("" for none)."""
        got = self.__dict__.get("_lock_cats")
        if got is None or got[0] is not self.client:
            got = (self.client, {})
            self._lock_cats = got
        return got[1]

    def _lock_learn(self, wanted: dict[str, set[str]]) -> None:
        """The categories of *wanted* (per mode, ids) read from the source's
        catalogue on the pool - its lists as the client holds them, a
        portal's only as loaded before - then whatever was held back for
        want of them shown (_lock_cats_in)."""
        import threading
        if threading.current_thread() is not threading.main_thread():
            return
        client = self.client
        failed_at = self.__dict__.get("_lock_failed")
        if failed_at is not None and failed_at[0] is client \
                and time.monotonic() - failed_at[1] < LOCK_RETRY_S:
            return                      # held back meanwhile; asked again later
        asking = self.__dict__.get("_lock_asking")
        if asking is None or asking[0] is not client:
            asking = (client, set())
            self._lock_asking = asking
        todo = {m: {i for i in ids if (m, i) not in asking[1]} for m, ids in wanted.items()}
        todo = {m: ids for m, ids in todo.items() if ids}
        if not todo:
            return
        asking[1].update((m, i) for m, ids in todo.items() for i in ids)

        def work():
            return client, {m: catalogue_cats(client, m, ids) for m, ids in todo.items()}

        def failed(_msg=None) -> None:
            if self.__dict__.get("_lock_asking", (None,))[0] is client:
                asking[1].difference_update((m, i) for m, ids in todo.items() for i in ids)
            self._lock_failed = (client, time.monotonic())

        run_async(self.pool, work, self._lock_cats_in, failed)

    def _lock_cats_in(self, got) -> None:
        client, found = got
        if client is not self.client:
            return
        known = self._lock_known()
        for mode, cats in found.items():
            known.setdefault(mode, {}).update(cats)
        if not self.__dict__.pop("_lock_held", False):
            return
        held = getattr(self, "_held_rows_in", None)
        if callable(held):
            held("lock")

    def _channel_hidden(self, it, kind: str) -> bool:
        # A row carrying its own kind is judged by THAT, not by the view's.
        # In the mixed views (Favorites "All", Watched, History) the
        # view-derived kind is "fav" for every row, so every one of them was
        # looked up in the LIVE hidden list: a hidden movie stayed visible
        # there, and - the real damage - a favourite movie vanished when an
        # unrelated channel happened to share its id, because provider ids
        # are only unique within a type.
        row = it.get("_kind") or it.get("_ekind")
        kind = {"live": "live", "fav": "live", "movie": "vod", "vod": "vod",
                "series": "series"}.get(row, kind)
        if kind not in ("live", "vod", "series", "fav"):
            return False
        key = self._item_key(it)
        if key is None:
            return False
        ov_mode = "live" if kind == "fav" else kind
        return self.channel_ov.is_hidden(ov_mode, key)

    def _content_kind(self) -> str:
        """The kind of content the middle list is currently showing.
        Same as self.mode except inside the Favorites view, where the
        selected section decides whether the rows are channels ('fav',
        painted like live), movies ('vod') or series ('series')."""
        if self.series_ctx:
            return "episode"
        if self.mode == "fav":
            return {"movie": "vod", "series": "series", "radio": "radio",
                    "web": "web"}.get(self._fav_section, "fav")
        return self.mode

    def _on_list_populated(self) -> None:
        """Retire the loading strip/overlay once the model actually has rows.

        Wired to list_model.modelReset so it fires for every set_items path,
        including the ones that skip _apply_filter (startup load while the
        window is inactive, mw_search). Tolerates firing during early
        __init__, before the busy machinery exists."""
        if self.list_model.rowCount() <= 0:
            return
        if getattr(self, "_list_from_top", False):
            # Before a row is picked in it: a jump to what plays, and the row
            # a refresh keeps, scroll to theirs after this.
            self._list_from_top = False
            self.listw.scrollToTop()
        if hasattr(self, "_hide_busy") and hasattr(self, "notices"):
            self._hide_busy()

    def _apply_filter(self) -> None:
        # Radio's Search row asks the whole directory instead (mw_radio).
        if self.mode == "radio" and self._radio_search_hook():
            return
        # In a folder of Local files it looks through the subfolders too.
        if self.mode == "local" and self._local_search_hook():
            return
        # Every source: each source's rows under its heading (mw_every_source).
        if self.mode == "live" and self._xs_filter_hook():
            return
        text = self.search.text().lower().strip()
        kind = self._content_kind()
        if self.channel_ov.anything_hidden():
            items = [it for it in self.all_items
                     if not self._channel_hidden(it, kind)]
        else:
            # Nothing hidden (most lists): asking each of 80,000 films
            # took a third of a second on the GUI thread.
            items = list(self.all_items)
        kids = getattr(self, "_kids_keep", lambda _m: None)(kind)
        if kids is not None:
            # A kids profile: nothing the provider marks for adults, nor a
            # category named for them - "All" and "Recently added" too.
            items = [it for it in items if kids(it)]
        if text:
            keep = self._filter_keep(text)
            filtered = [it for it in items if keep(it)]
        else:
            filtered = items
        if kind in ("vod", "series") and getattr(self, "_smart_active", None):
            self._smart_filter(filtered)
            return
        filtered = self._sorted(filtered)
        if kind == "live":
            from .mw_variants import display
            display(self, filtered, self._show_filtered)
        else:
            self._show_filtered(filtered, kind)

    def _show_filtered(self, filtered: list, kind: str, scope=None, grouped=None) -> None:
        if scope is None:
            self.list_model.set_items(filtered, kind)
        else:
            self.list_model.set_items(filtered, kind, scope=scope, grouped=grouped)
        if getattr(self, "_pending_jump_key", None) is not None:
            # Match the armed key itself (for every playing-item jump it equals
            # the playing key, so this is the same select - but the back-from-
            # episodes landing arms the SERIES row, which isn't what's playing).
            if self._try_select_key(self._pending_jump_key):
                self._pending_jump_key = None
        getattr(self, "_refresh_place_back", lambda: None)()   # the row a refresh kept (#40)
        # The list is populated now, so clear any loading strip/overlay - a
        # gen-discarded async load (e.g. rapid Home<->TV toggling) could leave
        # the "Loading channels…" overlay stuck on until the next selection.
        self._hide_busy()
        if self.mode == "fav" and not self.series_ctx and not self.all_items:
            self._set_list_status(tr({"movie": "fav_empty_movies",
                                      "series": "fav_empty_series"}.get(
                                          self._fav_section, "fav_empty_channels")))
        elif kind == "history" and not self.all_items:
            self._set_list_status(tr("history_empty"))
        else:
            self._set_list_status(self._count_text(kind, len(filtered)))
        # The TV place's header and Recently watched (mw_place_tv).
        shown = getattr(self, "_place_tv_list_shown", None)
        if shown is not None:
            shown()
        # The Guide page over TV follows the list's category (mw_guide).
        follow = getattr(self, "_guide_follow_list", None)
        if follow is not None:
            follow()
