"""A cast member's titles at the source, as a page of the middle pane, in
the window (``_PersonMixin``; ui/person_page.py draws it).

A cast member clicked in the detail column (mw_detail_media): TMDB is asked
for their films and series once (``get_person_credits``, by their TMDB id,
else their name looked up first), and those the source has - as its lists
show them: hidden and locked categories, a kids profile's limits
(``_find_playlist_matches``) - are their page. A click picks one and the
detail column shows it; a double click or Enter plays a film (with the
resume question, as the list's double click asks it) or opens a series'
page; nothing starts by itself. Back, Esc, Backspace and the mouse's back
button go to where the page was opened from - the series' page, Search, or
the place under it, as it was.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PyQt6 import sip
from PyQt6.QtGui import QPixmap

from ..core import film_view as fv
from ..core.log import log
from ..core.workers import tmdb_url_from_provider
from ..i18n import tr

if TYPE_CHECKING:
    from .person_page import PersonPage


class _PersonMixin:
    """MainWindow mixin: a cast member's page."""

    _person_page: PersonPage | None = None
    _pp_token = 0
    _pp_back: Any = None
    _pp_matches: list = []

    # -- where it is ---------------------------------------------------------------

    def _person_page_showing(self) -> bool:
        page = self._person_page
        stack = getattr(self, "_mid_stack", None)
        return (page is not None and stack is not None and not sip.isdeleted(page)
                and stack.currentWidget() is page)

    def _ensure_person_page(self) -> PersonPage:
        page = self._person_page
        if page is not None and not sip.isdeleted(page):
            return page
        loader = getattr(self, "poster_art", None) or getattr(self, "logos", None)
        from .person_page import PersonPage
        page = PersonPage(loader)
        page.back_requested.connect(self._leave_person_page)
        page.picked.connect(self._pp_picked)
        page.activated.connect(self._pp_activated)
        page.menu_requested.connect(self._pp_menu)
        page.filter_changed.connect(lambda _k: self._pp_render())
        self._person_page = page
        self._mid_stack.addWidget(page)
        return page

    # -- opening it ----------------------------------------------------------------

    def _open_person_page(self, name: str, person_id: Any = None, photo: str = "") -> None:
        """*name*'s titles at the source (TMDB tells which are theirs);
        *photo* their picture where the caller has it (Search's People)."""
        if not name or self.tmdb is None:
            return
        stack = self._mid_stack
        current = stack.currentWidget()
        if current is not self._person_page:
            self._pp_back = current
        if getattr(self, "_focus_mode", False):
            self._set_focus_mode(False)
        page = self._ensure_person_page()
        self._pp_token += 1
        token = self._pp_token
        self._pp_matches = []
        size = getattr(self, "_poster_size_now", None)
        if callable(size):
            page.view.set_size(size())             # the posters' size Movies and Series share
        page.set_person(name)
        page.set_note(tr("actor_lookup_filmography"))
        stack.setCurrentWidget(page)
        page.view.setFocus()
        self._pp_photo(name, token, photo)

        def with_titles(titles: list[str]) -> None:
            if token != self._pp_token:
                return
            page.set_note(tr("actor_searching_playlist"))
            self._find_playlist_matches(list(titles or []), with_matches)

        def with_matches(matches: list) -> None:
            if token != self._pp_token:
                return
            self._pp_matches = list(matches or [])
            self._pp_render()

        def with_person_id(pid: Any) -> None:
            if token != self._pp_token:
                return
            if not pid:
                page.set_note(tr("actor_not_found_tmdb", name=name))
                return
            credits = self.tmdb.get_person_credits(pid, with_titles)
            if credits is not None:
                with_titles(credits)

        try:
            if person_id:
                with_person_id(person_id)
            else:
                page.set_note(tr("actor_lookup_member"))
                pid = self.tmdb.resolve_person_id(name, with_person_id)
                if pid is not None:
                    with_person_id(pid)
        except Exception:
            log.exception("person page: the lookup failed")
            page.set_note(tr("actor_not_found_tmdb", name=name))

    def _pp_photo(self, name: str, token: int, photo: str = "") -> None:
        """Their photo: the one given, else as TMDB gave it with the
        title's cast."""
        cast = (getattr(self, "_tmdb_details", None) or {}).get("cast") or []
        url = photo or next((c.get("profile_url") for c in cast
                             if isinstance(c, dict) and c.get("name") == name
                             and c.get("profile_url")), None)
        loader = getattr(self, "poster_art", None)
        if not url or loader is None:
            return

        def got(pm: QPixmap | None) -> None:
            page = self._person_page
            if token == self._pp_token and page is not None and not sip.isdeleted(page):
                page.set_photo(pm)

        loader.get(url, got)

    # -- what it shows -------------------------------------------------------------

    def _pp_render(self) -> None:
        page = self._person_page
        if page is None or sip.isdeleted(page):
            return
        matches = self._pp_matches
        films = sum(1 for _it, k in matches if k == "vod")
        series = len(matches) - films
        page.set_counts(films, series)
        want = page.current_filter()
        shown = [(it, k) for it, k in matches if want == "all" or k == want]
        page.set_cards([self._pp_card(it, k) for it, k in shown])
        page.set_note("" if matches else tr("actor_no_matches"))

    def _pp_card(self, it: dict, kind: str):
        title = str(it.get("name") or it.get("title") or "")
        year = fv.year_of(it)
        line = " · ".join(p for p in (year, tr("misc_movie") if kind == "vod"
                                      else tr("misc_series")) if p)
        cover = getattr(self, "cover", None)
        image = (cover.cover_url(it, kind) if cover is not None
                 else (it.get("stream_icon") or it.get("cover") or ""))
        if not image:
            raw = it.get("stream_icon") or it.get("cover") or ""
            image = tmdb_url_from_provider(raw) or raw
        from .person_page import poster_card
        return poster_card(title, line, image or "", f"{kind}:{self._item_key(it)}", (it, kind))

    # -- what it does --------------------------------------------------------------

    def _pp_picked(self, data: Any) -> None:
        """A title picked: the detail column shows it (nothing plays)."""
        if not isinstance(data, tuple) or len(data) != 2:
            return
        it, kind = data
        try:
            self._show_detail_elsewhere(it, kind)
        except Exception:
            log.exception("person page: the column under the video was not drawn")

    def _pp_activated(self, data: Any) -> None:
        if not isinstance(data, tuple) or len(data) != 2:
            return
        it, kind = data
        if kind == "series":
            self._open_series_page(it)
        elif kind == "vod":
            self._film_play(it, None)

    def _pp_menu(self, data: Any, at) -> None:
        if isinstance(data, tuple) and len(data) == 2:
            self._md_menu_elsewhere(data[0], data[1], at)

    # -- leaving it ----------------------------------------------------------------

    def _close_person_page(self) -> None:
        """The list back in the middle pane (the page kept, hidden); a
        lookup still on its way forgotten."""
        self._pp_token += 1
        if self._person_page_showing():
            self._mid_stack.setCurrentIndex(0)

    def _leave_person_page(self) -> None:
        """Back where it was opened from: a series' page or Search as they
        were, else the place under it; the column follows what is picked
        there again."""
        if not self._person_page_showing():
            return
        back, self._pp_back = self._pp_back, None
        self._close_person_page()
        stack = self._mid_stack
        series = getattr(self, "_series_page", None)
        search = getattr(self, "_search_page", None)
        if back is not None and back is series and not sip.isdeleted(back):
            stack.setCurrentWidget(back)
            self._relight_nav()
            self._sp_detail()
            return
        if back is not None and back is search and not sip.isdeleted(back):
            stack.setCurrentWidget(back)
            self._relight_nav()
            return
        self._return_to_place()
        idx = self.listw.currentIndex()
        self._on_current_changed(idx)
