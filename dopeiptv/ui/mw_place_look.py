"""MainWindow mixin: what the places show - room for the list.

The choices are core/places.py's, each profile its own (Popular right now
keeps the household's keys on Posters & info), and all of them are on
Settings > Appearance > What the places show; a change shows at once, and a
profile switch shows that person's:

* the sidebar's entries a person never uses taken out (Guide, Search, Local
  files, Radio, Recordings - never Mine, TV, Movies, Series): gone from the
  full and the folded sidebar and from the rail, their places still open
  from their shortcuts, the command palette and the menus; the hairline
  between the groups goes with the last entry under it;
* the entries folded into a compact block of icons at the sidebar's top
  (the chevron under them, ui/nav_widgets.PlacesLayout), the full sidebar's
  alone - the icon rail stays as it is;
* a row over a place's list hidden from its heading ("Hide this row":
  Recently watched, Continue, Popular right now, what records now, My
  stations): at once, with a passing note saying where it comes back;
* Just the list: no rows over TV, Movies, Series and Local files, every
  place's header compact (Recordings' and Radio's too), Movies and Series
  as rows and TV compact - what each opens as while it is on, never stored
  over the person's own choice; a pick on a place's own switch holds for
  the session.

A place adopts it in a few calls: its rows named (``CardRow.set_hide_key``
with a row of ``places.ROWS``, ``hide_requested`` to ``_place_row_hide``)
and filled only while ``_place_row_shown(name)``; its page made compact
with ``_place_look_adopt(page)`` (anything with ``set_compact``); its own
grid / list or density read through ``_place_view`` and kept through
``_place_view_pick``. Nothing here plays, fetches or opens a connection.
"""

from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QToolButton

from ..core import places, view_size
from ..core.log import log
from ..i18n import tr
from . import a11y
from .notices import hub_of


class _PlaceLookMixin:
    """MainWindow mixin: the sidebar's entries and fold, the rows over the
    places' lists, Just the list."""

    #: What a place's own switch picked while Just the list is on (this
    #: session only), by place; None: nothing picked.
    _jl_views: dict | None = None
    #: The two buttons at the end of each place's header (``_place_header_tools``).
    _place_tools: list | None = None
    #: Each header's Edit folder, as (header, button): shown only while a
    #: ★ folder is the list (mw_fav_folders' ``_fav_edit_tool_sync``).
    _place_folder_tools: list | None = None
    _jl_was: bool | None = None

    # -- the sidebar ----------------------------------------------------------------

    def _place_look_init(self) -> None:
        """At build: the entries the profile took out, the block folded."""
        if getattr(self, "_nav_avail", None) is None:
            self._nav_avail = {}
        self._jl_was = places.just_list(self.settings)
        self._apply_places_fold()

    def _apply_nav_visibility(self) -> None:
        """Each entry shown while its place has something (a source's TV,
        Movies, Series and the guide: main_window's probe) and the person
        has not taken it out; the hairline between the groups while the
        column has a lower group to set apart."""
        btns = getattr(self, "nav_btns", None)
        if not btns:
            return
        gone = set(places.hidden(self.settings))
        # A kids profile has no Local files and no Recordings: nothing says
        # what is in them (mw_profiles.KIDS_NEVER) - nor Radio while it
        # sees only what a grown-up allows.
        never = getattr(self, "_kids_never_places", None)
        if callable(never):
            gone |= never()
        avail = getattr(self, "_nav_avail", None) or {}
        for key, b in btns.items():
            place = places.PLACE_OF_NAV.get(key, key)
            b.setVisible(bool(avail.get(key, True)) and place not in gone)
        rule = getattr(self, "_places_rule", None)
        if rule is not None:
            lay = getattr(self, "_places_lay", None)
            folded = lay is not None and lay.is_folded()
            rule.setVisible(not folded and places.lower_shown(self.settings))

    def _toggle_places_fold(self) -> None:
        """The chevron under the places: folded into their compact block, or
        in full again - kept for the profile; the entry lit stays lit."""
        on = not places.folded(self.settings)
        self.settings.setValue(places.FOLDED_KEY, "true" if on else "false")
        log.info("places: %s", "folded" if on else "in full")
        btn = getattr(self, "_places_fold_btn", None)
        had = btn is not None and btn.hasFocus()
        self._apply_places_fold()
        if had:
            btn.setFocus(Qt.FocusReason.OtherFocusReason)

    # -- the rows over the lists --------------------------------------------------

    def _place_row_shown(self, name: str) -> bool:
        """Whether row *name* (core/places.ROWS) shows now."""
        return places.row_shown(self.settings, name)

    def _place_row_hide(self, name: str) -> None:
        """"Hide this row" from a row's heading: hidden at once and kept
        (Popular right now in its own key on Posters & info), and a passing
        note says where it comes back."""
        row = places.ROWS.get(name)
        if row is None:
            return
        log.info("places: the row %s hidden from its heading", name)
        if places.set_row(self.settings, name, False) and not row.own:
            self._popular_changed()        # Movies' and Series' tops ask again
        self._places_look_changed("row")
        page = tr("set_page_appearance" if row.own else "set_page_posters")
        # Pointing the way the words read (Qt does not mirror it).
        where = f"{tr('settings_title')} {'‹' if self.isRightToLeft() else '›'} {page}"
        # A little longer than a passing word: it says where to look.
        hub_of(self).note(tr("row_hidden_note", row=tr(row.words), where=where),
                          ms=6000, key=f"row_hidden:{name}")

    # -- Just the list ---------------------------------------------------------------

    def _place_compact(self) -> bool:
        """The places' headers compact: Just the list."""
        return places.just_list(self.settings)

    def _place_view(self, place: str, stored: str) -> str:
        """What *place* opens as: the person's own choice (*stored*), or
        while Just the list is on its plain form (rows, compact) - or what
        its switch picked since, this session."""
        if not places.just_list(self.settings):
            return stored
        picked = (self._jl_views or {}).get(place)
        return picked or places.view_of(self.settings, place, stored)

    def _place_view_pick(self, place: str, value: str, key: str) -> None:
        """A place's own switch picked *value*: kept in *key* - or, while
        Just the list is on, for the session alone, so the person's own
        choice is there as it was once it is off."""
        if places.just_list(self.settings):
            if self._jl_views is None:
                self._jl_views = {}
            self._jl_views[place] = value
        else:
            self.settings.setValue(key, value)

    def _place_header_tools(self, header) -> None:
        """The category column's button the list's strip has, at the end of
        a place's header - TV, Movies and Series alike: it presses the
        strip's own, so their key, state and words are one; the first to
        step aside on a narrow pane (PageHeader). Hiding the whole list is
        the View menu's, not a button here: a rare move, and its arrows
        read as full screen."""
        side = QToolButton()
        side.setObjectName("PlaceSideTool")
        side.clicked.connect(lambda: self.side_btn.toggle())
        header.add_tail(side)
        if self._place_tools is None:
            self._place_tools = []
        self._place_tools.append(side)
        # Edit folder… while a ★ folder is the list: before the category
        # column's button, and the first of them to step aside.
        edit = QToolButton()
        edit.setObjectName("PlaceFolderTool")
        edit.clicked.connect(self._fav_edit_picked)
        header.add_tail(edit, before=True)
        header.set_off(edit, True)
        if self._place_folder_tools is None:
            self._place_folder_tools = []
        self._place_folder_tools.append((header, edit))
        self._place_tools_restyle()
        sync = getattr(self, "_fav_edit_tool_sync", None)
        if callable(sync):
            sync()

    def _place_tools_restyle(self) -> None:
        """The button's mark in the theme's ink and its words - the strip's
        own, with the key in force (mw_shortcuts)."""
        live = []
        for side in self._place_tools or ():
            if sip.isdeleted(side):
                continue
            live.append(side)
            side.setIcon(self._nav_icon("sidebar", 15))
            side.setIconSize(QSize(15, 15))
            side.setToolTip(self.side_btn.toolTip())
            side.setAccessibleName(a11y.without_key(self.side_btn.toolTip()))
        self._place_tools = live
        for _header, edit in self._place_folder_tools or ():
            if sip.isdeleted(edit):
                continue
            edit.setIcon(self._nav_icon("pen", 15))
            edit.setIconSize(QSize(15, 15))
            edit.setToolTip(tr("ctx_edit_folder"))
            edit.setAccessibleName(tr("ctx_edit_folder").rstrip("…."))

    def _place_look_adopt(self, page) -> None:
        """A place's page just made: compact as Just the list says."""
        fn = getattr(page, "set_compact", None)
        if callable(fn):
            fn(self._place_compact())

    def _place_look_pages(self) -> list:
        out = []
        for name in ("_place_tv_top", "_films_place", "_place_series", "_lp_page", "_rp_page",
                     "_rap_page"):
            page = getattr(self, name, None)
            if page is not None and not sip.isdeleted(page):
                out.append(page)
        return out

    # -- shown again ------------------------------------------------------------------

    def _place_look_apply(self) -> None:
        """The sidebar and the places' pages as the profile's choices say:
        the entries, the fold, the headers, what Movies, Series and TV open
        as. Each place's rows are its own refresh's (_places_look_changed
        asks them)."""
        jl = places.just_list(self.settings)
        if jl != self._jl_was:
            self._jl_views = None           # a new period: the plain forms again
            self._jl_was = jl
        self._apply_places_fold()
        compact = self._place_compact()
        for page in self._place_look_pages():
            try:
                page.set_compact(compact)
            except Exception:
                log.exception("places: a header not made compact")
        try:
            films = getattr(self, "_pf_view", None)
            if films is not None and not sip.isdeleted(films):
                want = self._pf_layout()
                if films.layout_kind != want:
                    films.set_layout(want)
                self._pf_header()
            series = getattr(self, "_place_series", None)
            if series is not None and not sip.isdeleted(series):
                want = self._place_series_layout()
                if series.grid.layout_kind != want:
                    series.grid.set_layout(want)
                if self._place_series_active():
                    self._place_series_head()
            if getattr(self, "_place_tv_top", None) is not None and self._place_tv_active():
                self._place_tv_sync()
            self._poster_size_show()        # a profile's own, or sync's
        except Exception:
            log.exception("places: a view not shown as Just the list says")

    # -- the posters' size: Movies and Series, one for both -----------------------------

    def _poster_size_now(self) -> str:
        return view_size.poster_size(self.settings)

    def _poster_size_pick(self, size: str) -> None:
        """Movies', Series' or Home's folders' size button: kept for all
        three (the profile's own) and shown in each."""
        size = view_size.valid(size)
        if getattr(self, "_demo_kept", None) is None:   # the demo keeps nothing
            self.settings.setValue(view_size.POSTER_KEY, size)
        self._poster_size_show(size)

    def _poster_size_show(self, size: str = "") -> None:
        """The posters at *size* (else the profile's) in whichever of the
        two places is made, each header's button on it."""
        size = view_size.valid(size or self._poster_size_now())
        films = getattr(self, "_films_place", None)
        view = getattr(self, "_pf_view", None)
        series = getattr(self, "_place_series", None)
        for page, cards in ((films, view), (series, getattr(series, "grid", None))):
            if page is None or cards is None or sip.isdeleted(page) or sip.isdeleted(cards):
                continue
            cards.set_size(size)
            page.header.set_size_key(size)
        mitt_page = getattr(self, "_mitt_page", None)     # Home's folders' posters
        if mitt_page is not None and not sip.isdeleted(mitt_page):
            mitt_page.set_folder_size(size)

    def _places_look_changed(self, reason: str = "") -> None:
        """What the places show changed (Settings, a row's heading, a
        profile, sync): shown at once - the sidebar, the headers, the views,
        and each place's rows asked again."""
        self._place_look_apply()
        steps = (("tv", self._place_look_tv_rows), ("films", self._place_look_films_rows),
                 ("series", self._place_look_series_rows),
                 ("local", self._place_look_local_rows),
                 ("rec", self._place_look_rec_rows), ("radio", self._place_look_radio_rows),
                 ("music", getattr(self, "_place_look_music_rows", lambda: None)))
        for place, fn in steps:
            try:
                fn()
            except Exception:
                log.exception("places: %s's rows not shown again (%s)", place, reason)

    def _place_look_tv_rows(self) -> None:
        if getattr(self, "_place_tv_top", None) is not None and self._place_tv_active():
            self._place_tv_recent()

    def _place_look_films_rows(self) -> None:
        # Popular right now asked again as well: what was told while it was
        # off (Just the list) was nothing.
        if getattr(self, "_films_place", None) is not None:
            self._pf_popular_changed()

    def _place_look_series_rows(self) -> None:
        place = getattr(self, "_place_series", None)
        if place is not None and not sip.isdeleted(place) and self._place_series_active():
            self._place_series_sigs = {}
            self._place_series_rows()

    def _place_look_local_rows(self) -> None:
        if getattr(self, "_lp_page", None) is not None:
            self._lp_cont_sig = None
            if self._place_local_active():
                self._lp_rows_refresh()

    def _place_look_rec_rows(self) -> None:
        if getattr(self, "_rp_page", None) is not None:
            self._rp_now_refresh()

    def _place_look_radio_rows(self) -> None:
        if getattr(self, "_rap_page", None) is not None and self._place_radio_active():
            self._rap_favs_refresh()
