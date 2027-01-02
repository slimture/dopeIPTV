"""MainWindow mixin: the Search page - one search across every source, a
place in the middle pane where the lists are (ui/search_page.py draws it,
core/search_all.py matches, services/search_sources.py reads the sources).

It opens from its entry in the sidebar, Ctrl+Shift+F (a rebindable key),
the guide's Search button and the command palette's "Search everywhere for
…". Each source's lists and the guide this computer has of it are read off
the window's thread, once a session: a portal's only as far as they were
loaded before, a guide never downloaded for it. A query is matched on a
worker of its own, the newest typed winning; nothing searched is kept but
the page's own query and results while the app runs - and not even those
past leaving the page during private viewing.

A hit acts through the window's own paths:

- a channel, or a programme on now, plays its channel in the docked player
  (the page stays) - one of another source without switching the source in
  use, as failover plays one (mw_failover._play_other_source): its address
  asked for off the window's thread only now, its own user agent, counted
  against its own account, the status line saying "from <source>";
- a programme later sets a reminder (its menu: Remind me, Record) - one of
  another source in that source's own reminders, which fire whichever
  source is in use (mw_reminders), its recording asking that source for
  its address when it starts (mw_recording's LATER);
- a film plays with the usual resume question, a series opens its page and
  Back comes here again, results and scroll as they were. Both need the
  source in use (its resume points, History, Trakt marks and a media
  server's reports are the source in use's): one of another source is
  switched to first - the page and its results stay.

Searching opens no stream; only playing a hit does, through the usual path
with its usual checks.

People, where TMDB is used and offline mode is off: TMDB is asked for the
words typed only while the page's People chip is picked - its own choice,
the row under All that offers it says TMDB is asked - once typing has
rested `PEOPLE_WAIT_MS`, the newest words winning; nothing of it is kept
(providers/metadata.PosterResolver.find_people). A person picked opens
their titles at the source (mw_person), and Back comes here again.
"""

from __future__ import annotations

import json
import time
from functools import partial
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QObject, QPoint, QThreadPool, QTimer
from PyQt6.QtWidgets import QApplication, QMenu

from ..core import nerd, offline, privacy, profiles
from ..core import search_all as sa
from ..core.log import log
from ..core.palette_match import words
from ..core.privacy import for_log
from ..core.stores import FAV_DEFAULT_GROUP, CategoryOverrides, ChannelOverrides
from ..core.workers import run_async
from ..i18n import tr
from ..services import search_sources as ss
from ..services.failover import Shown
from .mw_pane_follow import from_pane
from .notices import hub_of
from .search_page import SearchPage

#: Why a source was searched only in part, as the page says it.
_PARTLY = {sa.PAGED: "sa_partly_paged", sa.FAILED: "sa_partly_failed",
           sa.GUIDE_CUT: "sa_partly_guide"}
_MODES = ("live", "vod", "series")


def _sources_group(n: int) -> str:
    """Sources read together for the search, as one line."""
    return tr("notice_reading_sources", n=n)


class _SearchAllMixin:
    """MainWindow mixin: the Search page."""

    _search_page: SearchPage | None = None
    _sa_sources: ss.Sources | None = None
    _sa_latest: sa.Latest | None = None
    _sa_pools: tuple[QThreadPool, QThreadPool] | None = None
    _sa_loading: set | None = None
    _sa_play_gen = 0
    _sa_switch_gen = 0
    #: Who the results were found for (the profile, kids, the lock).
    _sa_made_for: tuple | None = None
    _search_hold = False
    #: People: TMDB asked this long after the words typed last changed.
    PEOPLE_WAIT_MS = 500
    _sa_people_timer: Any = None
    _sa_people_q = ""
    _sa_people_gen = 0
    #: The guide weeks are let go this long after the page is left (a big
    #: one is tens of MB); the next search reads them again.
    SA_RELEASE_MS = 5 * 60 * 1000
    _sa_release: Any = None

    # -- where it is ------------------------------------------------------------------

    def _search_page_showing(self) -> bool:
        page = self._search_page
        stack = getattr(self, "_mid_stack", None)
        return page is not None and stack is not None and stack.currentWidget() is page

    def _search_page_visible(self) -> bool:
        return self._search_page_showing() and self._search_page.isVisible()

    def _ensure_search_page(self) -> SearchPage:
        page = self._search_page
        if page is None:
            page = SearchPage(self.logos)
            page.query_changed.connect(self._sa_query)
            page.activated.connect(self._sa_activate)
            page.menu_requested.connect(self._sa_menu)
            page.shown_changed.connect(self._sa_page_shown)
            page.people_wanted.connect(self._sa_people_wanted)
            page.person_activated.connect(self._sa_person)
            self._search_page = page
            self._mid_stack.addWidget(page)
        return page

    def _sa_pool(self, which: int) -> QThreadPool:
        """The page's own workers: [0] reads the sources (two at a time,
        never two for one source), [1] matches (one at a time: the newest
        query wins anyway)."""
        if self._sa_pools is None:
            parent = self if isinstance(self, QObject) else None
            loads, queries = QThreadPool(parent), QThreadPool(parent)
            loads.setMaxThreadCount(2)
            queries.setMaxThreadCount(1)
            self._sa_pools = (loads, queries)
        return self._sa_pools[which]

    def _sa_store(self) -> ss.Sources:
        if self._sa_sources is None:
            self._sa_sources = ss.Sources()
        return self._sa_sources

    # -- letting the guide weeks go ---------------------------------------------------

    def _sa_new_timer(self) -> Any:
        return QTimer(self if isinstance(self, QObject) else None)

    def _sa_release_timer(self) -> Any:
        timer = self._sa_release
        if timer is None:
            timer = self._sa_release = self._sa_new_timer()
            timer.setSingleShot(True)
            timer.setInterval(self.SA_RELEASE_MS)
            timer.timeout.connect(self._sa_release_guides)
        return timer

    def _sa_page_shown(self, shown: bool) -> None:
        """The page on screen again: its guide weeks stay. Left: they go a
        while after (SA_RELEASE_MS), unless it comes back first."""
        timer = self._sa_release_timer()
        if shown:
            timer.stop()
        else:
            timer.start()

    def _sa_release_guides(self) -> None:
        """Every guide week let go now (one a worker reads is not kept), and
        every source's films and series - its catalogue and its lists as
        read - on the page's own worker, where they are freed: read back from
        what each source holds when the page is next used, not asked of it
        (services/search_sources.Sources.release_lists, #57)."""
        store = self._sa_sources
        if store is not None:
            gone = store.release_guides()
            if gone:
                log.info("search: %d guide weeks let go", gone)
            run_async(self._sa_pool(0), store.release_lists, self._sa_lists_let_go,
                      lambda _e: None)

    @staticmethod
    def _sa_lists_let_go(rows: int) -> None:
        if rows:
            log.info("search: %d films and series let go", rows)

    def _search_sources_changed(self) -> None:
        """A source added, removed or edited (the avatar shows it): what was
        read of one removed or changed goes at once."""
        store = self._sa_sources
        if store is not None and getattr(self, "playlist_store", None) is not None:
            store.keep({p.source.id: ss.signature(p.playlist) for p in self._sa_plans()})

    # -- opening it, leaving it --------------------------------------------------------

    def _shortcut_search(self) -> None:
        self._open_search_page()

    def _open_search_page(self, text: str | None = None) -> None:
        """The Search page in the middle pane, the field focused - with
        *text* in it and looked up when given (the palette's row)."""
        if getattr(self, "_tv_on", False):
            return                      # TV mode has a search of its own
        if getattr(self, "_player_fs", False):
            # The video fills the screen and the pane is folded away: back
            # to the window, the video playing on docked - else the page
            # went into the hidden pane and nothing showed.
            self._exit_player_fullscreen()
        active = QApplication.activeWindow()
        if active is not None and active is not self:
            # From the guide's window: the page is the main window's.
            self.raise_()
            self.activateWindow()
        if getattr(self, "_focus_mode", False):
            self._set_focus_mode(False)
        if not self._search_page_showing():
            # Left some other way meanwhile (the Guide, a series): nothing of
            # it kept while viewing privately.
            self._sa_forget_if_private()
        page = self._ensure_search_page()
        page.set_people_on(self._sa_people_ok())
        self._mid_stack.setCurrentWidget(page)
        self._place_entered("search")
        made_for = self._sa_result_key()
        if self._sa_made_for is not None and self._sa_made_for != made_for:
            # Found for another profile, with the lock open, or before a
            # source's rules changed: not shown.
            page.show_results(None, keep_place=False)
            self._sa_made_for = None
        self._sa_prepare()
        if text is not None:
            page.set_query(text)
        elif page.query().strip() and page.results is None:
            self._sa_query(page.query())
        page.focus_field()

    def _close_search_page(self) -> None:
        """The list back in the middle pane; the page is kept, hidden, with
        its query and results for the next visit (not while viewing
        privately)."""
        if self._search_page_showing():
            self._mid_stack.setCurrentIndex(0)
            self._sa_forget_if_private()

    def _leave_search_page(self) -> None:
        """Back where you were: the place under it, as it was left, with its
        entry lit (mw_places)."""
        if not self._search_page_showing():
            return
        self._close_search_page()
        self._return_to_place()

    def _search_escape(self) -> None:
        """Esc on the page: the field emptied first, then the page left."""
        page = self._search_page
        if page is not None and page.escape():
            return
        self._leave_search_page()

    def _search_category_clicked(self, _item=None) -> None:
        if self._search_page_showing():
            self._close_search_page()
            self._check_nav(self._nav_key_for_mode(self.mode))

    def _sa_back_from_series(self) -> None:
        """Back on a series' page opened from here: the page as it was."""
        page = self._ensure_search_page()
        self._mid_stack.setCurrentWidget(page)
        self._check_nav("search")
        page.view.setFocus()

    def _sa_forget_if_private(self) -> None:
        if privacy.private() and self._search_page is not None:
            self._sa_latest_gen()
            self._sa_people_gen += 1
            self._search_page.forget_people()
            self._search_page.field.blockSignals(True)
            self._search_page.field.clear()
            self._search_page.field.blockSignals(False)
            self._search_page.show_results(None, keep_place=False)
            self._sa_made_for = None

    # -- the sources ------------------------------------------------------------------

    def _sa_who(self) -> tuple:
        kids = bool(getattr(self, "_profile_kids", lambda: False)())
        locked = kids or not getattr(self.parental, "session_unlocked", False)
        return (profiles.active_id(), kids, locked)

    def _sa_made_key(self, plans: list[ss.Plan] | None = None) -> tuple:
        """What results are found for: whoever uses the window and every
        source's rules (a category hidden or locked since, a channel hidden
        by hand) - results made for another are not shown or acted on."""
        plans = self._sa_plans() if plans is None else plans
        return (self._sa_who(), tuple(p.key for p in plans))

    def _sa_result_key(self, plans: list[ss.Plan] | None = None) -> tuple:
        # Only the search page keeps programme actions. Do not invalidate
        # Every source's channel lists when just the guide changes.
        plans = self._sa_plans() if plans is None else plans
        return (self._sa_made_key(plans),
                tuple((p.local_file, p.guide_delay, getattr(p.guide, "revision", None),
                       id(p.guide), id(getattr(p.guide, "_by_id", None)),
                       id(getattr(p.guide, "_by_name", None))) for p in plans))

    def _sa_plans(self) -> list[ss.Plan]:
        """Every source searched, as the window has it now (its thread):
        the user's order, what each one's lists leave out, the source in
        use with the window's own client and guide."""
        from ..core import guide_files
        store = getattr(self, "playlist_store", None)
        active = str(store.active_id or "") if store is not None else ""
        playlists = ss.searchable(store.playlists()) if store is not None else []
        who = self._sa_who()
        kids, locked = who[1], who[2]
        plans: list[ss.Plan] = []
        # Offline mode: every source's downloads (providers/downloaded.py),
        # no guide - nothing asked of a provider (mw_offline).
        off = bool(getattr(self, "_offline", lambda: False)())
        if not any(str(p.get("id")) == active for p in playlists):
            # No source of the user's in use (the demo's channels).
            pl = {"id": active or "-", "name": getattr(self, "_base_title", "") or "dopeIPTV"}
            playlists = [pl, *playlists]
            active = str(pl["id"])
        for pl in playlists:
            pid = str(pl.get("id"))
            here = pid == active
            if here:
                cats, chans = self.overrides, self.channel_ov
            else:
                cats = CategoryOverrides(self.settings, f"category_overrides_{pid}")
                chans = ChannelOverrides(self.settings, f"channel_overrides_{pid}")
            shown = {m: Shown.of(cats, chans, locked, m) for m in _MODES}
            # "Only what a grown-up allows": this source's own (mw_profiles).
            allowed_of = getattr(self, "_kids_allowed", None)
            allowed = ({m: allowed_of(m, pid) for m in _MODES} if kids and callable(allowed_of)
                       else {})
            key = (ss.signature(pl), str(pl.get("name") or ""), who,
                   json.dumps(cats.data, sort_keys=True), json.dumps(chans.data, sort_keys=True),
                   tuple(sorted((m, tuple(sorted(v))) for m, v in allowed.items() if v is not None)),
                   off)
            if off:
                client = self.client if here else self._offline_client(pid)
                guide = None
            else:
                client = self.client if here else None
                guide = getattr(self, "xmltv", None) if here else None
            # For other sources use the same profile and source offset
            # as Every source. The active guide carries its own setting.
            delay = None
            if not here and not off and hasattr(self, "_xs_delay"):
                delay = self._xs_delay(pl)
            plans.append(ss.Plan(ss.source_of(pl), pl, shown, kids, allowed,
                                 client=client, guide=guide, key=key, delay_minutes=delay,
                                 local_file=guide_files.chosen(self.settings, pl)))
        return plans

    def _sa_prepare(self, plans: list[ss.Plan] | None = None) -> None:
        """Each source's lists, then its guide week, read off the window's
        thread - once: those not in yet, not being read, not given up on."""
        loading = self._sa_loading if self._sa_loading is not None else set()
        self._sa_loading = loading
        gave_up = self.__dict__.setdefault("_sa_gave_up", set())
        store = self._sa_store()
        plans = self._sa_plans() if plans is None else plans
        store.forget(p.source.id for p in plans)
        for plan in plans:
            pid = plan.source.id
            if pid in loading or (pid, plan.key) in gave_up:
                continue
            if store.ready(plan) is None:
                job = partial(_read_lists, store, plan)
            elif not store.done(plan):
                job = partial(_read_guide, store, plan)
            else:
                continue
            loading.add(pid)
            # Each source read is a job; read together they are one line
            # ("Reading your sources · 3").
            hub_of(self).start(tr("notice_reading_source", name=plan.source.name),
                               key="sa:" + pid, kind="search", group="sa_sources",
                               group_text=_sources_group, timeout_ms=5 * 60_000)
            run_async(self._sa_pool(0), job, partial(self._sa_source_in, pid),
                      partial(self._sa_source_failed, pid, plan.key))

    def _sa_source_in(self, pid: str, _got: Any = None) -> None:
        hub_of(self).end_key("sa:" + pid)
        if self._sa_loading is not None:
            self._sa_loading.discard(pid)
        page = self._search_page
        if page is None or sip.isdeleted(page):
            return
        showing = self._search_page_showing()
        if showing:
            # Its guide next, once its lists are in - while the page is
            # there: away from it nothing more is read (what was read goes
            # a while after, _sa_page_shown), and coming back reads on.
            self._sa_prepare()
        # More is in: the query again, the row picked and the scroll kept -
        # only while the page is on screen (coming back, it is as it was).
        if showing and page.query().strip():
            self._sa_query(page.query(), keep_place=True)
        elif not self._sa_loading or not showing:
            page.set_busy(False)

    def _sa_source_failed(self, pid: str, key: tuple, err: Any = None) -> None:
        log.info("search: a source was not read: %s", err)
        self.__dict__.setdefault("_sa_gave_up", set()).add((pid, key))
        self._sa_source_in(pid)

    def _search_source_refreshed(self) -> None:
        """Refresh: the source in use's lists and guide read anew next time."""
        store = self._sa_sources
        pl = self._active_source() if hasattr(self, "_active_source") else None
        if store is not None and pl is not None:
            store.drop(str(pl.get("id") or ""))
        self.__dict__.pop("_sa_gave_up", None)

    def _search_profile_changed(self) -> None:
        """Another profile: nothing found for the one before is shown, and
        the guide weeks made for it go at once."""
        page = self._search_page
        self._sa_latest_gen()
        self._sa_made_for = None
        self._sa_release_guides()
        if page is not None and not sip.isdeleted(page):
            page.field.blockSignals(True)
            page.field.clear()
            page.field.blockSignals(False)
            page.show_results(None, keep_place=False)

    # -- a query ------------------------------------------------------------------------

    def _sa_latest_gen(self) -> int:
        if self._sa_latest is None:
            self._sa_latest = sa.Latest()
        return self._sa_latest.bump()

    def _sa_query(self, text: str, keep_place: bool = False) -> None:
        """*text* looked up on the page's own worker, in what is in; the
        rows replace the page's once they are - if nothing newer was typed."""
        page = self._search_page
        if page is None:
            return
        page.set_people_on(self._sa_people_ok())
        gen = self._sa_latest_gen()
        terms = words(text)
        if not terms or len(" ".join(terms)) < sa.MIN_QUERY:
            page.show_results(None, keep_place=False)
            page.set_partial("")
            page.set_busy(False)
            return
        store = self._sa_store()
        plans = self._sa_plans()
        cats = [c for c in (store.ready(p) for p in plans) if c is not None]
        guides = [g for g in (store.guide_in(p) for p in plans) if g is not None]
        if not all(store.done(p) for p in plans):
            self._sa_prepare(plans)
        page.set_busy(bool(self._sa_loading))
        active = next((p.source.id for p in plans if p.client is not None), "")
        latest = self._sa_latest
        made_for = self._sa_result_key(plans)
        run_async(self._sa_pool(1),
                  partial(sa.search, text, cats, guides, time.time(), latest, gen, sa.CAP, active),
                  partial(self._sa_found, gen, keep_place, made_for),
                  partial(self._sa_search_failed, gen))

    def _sa_found(self, gen: int, keep_place: bool, made_for: tuple,
                  results: sa.Results | None) -> None:
        page = self._search_page
        latest = self._sa_latest
        if (results is None or page is None or sip.isdeleted(page)
                or latest is None or not latest.current(gen)):
            return
        if made_for != self._sa_result_key():
            if self._search_page_showing():
                self._sa_query(page.query(), keep_place=True)
            else:
                page.set_busy(False)
            return
        self._sa_made_for = made_for
        page.show_results(results, keep_place=keep_place)
        page.set_partial(tr("offline_search") if getattr(self, "_offline", lambda: False)()
                         else self._sa_partial_text(results))
        page.set_busy(bool(self._sa_loading))

    def _sa_search_failed(self, gen: int, err: Any = None) -> None:
        log.warning("search: the query failed: %s", err)
        page = self._search_page
        if page is not None and self._sa_latest is not None and self._sa_latest.current(gen):
            page.set_busy(False)

    # -- people (TMDB, only once its chip is picked) ----------------------------------

    def _sa_people_ok(self) -> bool:
        """People offered: TMDB used (not turned off) and not offline."""
        return getattr(self, "tmdb", None) is not None and not offline.on()

    def _sa_people_wanted(self, query: str) -> None:
        """The page's People picked with *query* typed: TMDB asked once the
        typing has rested, the newest words winning."""
        self._sa_people_q = query
        timer = self._sa_people_timer
        if timer is None:
            timer = self._sa_people_timer = self._sa_new_timer()
            timer.setSingleShot(True)
            timer.setInterval(self.PEOPLE_WAIT_MS)
            timer.timeout.connect(self._sa_people_ask)
        timer.start()

    def _sa_people_ask(self) -> None:
        page = self._search_page
        query = self._sa_people_q
        if page is None or sip.isdeleted(page) or not query:
            return
        if query != page.people_query() or page.filter != "people":
            return                      # typed on, or People left meanwhile
        resolver = getattr(self, "tmdb", None)
        if resolver is None or not self._sa_people_ok():
            page.set_people_on(False)
            return
        self._sa_people_gen += 1
        gen = self._sa_people_gen
        page.people_asking(query)
        if not resolver.find_people(query, partial(self._sa_people_in, gen, query)):
            page.show_people(query, None)

    def _sa_people_in(self, gen: int, query: str, people: list | None) -> None:
        page = self._search_page
        if gen != self._sa_people_gen or page is None or sip.isdeleted(page):
            return
        page.show_people(query, people)

    def _sa_person(self, person: dict) -> None:
        """A person picked: their titles at the source, Back here again."""
        name = str(person.get("name") or "")
        if name:
            self._open_person_page(name, person.get("id"), str(person.get("photo") or ""))

    @staticmethod
    def _sa_partial_text(results: sa.Results) -> str:
        """"Searched only in part: Portal (only the lists opened so far)" -
        or "" when every source was searched in full."""
        seen: dict[str, str] = {}
        for source, why in results.partial:
            if source.id not in seen and why in _PARTLY:
                seen[source.id] = tr("sa_partly_item", source=source.name or "?",
                                     why=tr(_PARTLY[why]))
        return tr("sa_partly", sources=", ".join(seen.values())) if seen else ""

    # -- what a hit does ----------------------------------------------------------------

    def _sa_is_active(self, source: sa.Source) -> bool:
        store = getattr(self, "playlist_store", None)
        if store is None:
            return True
        # With no source of the user's in use (the demo's channels) the
        # page searched the client in use under the active id, or "-"
        # (_sa_plans). A source removed since is none of them: its rows are
        # never played, reminded or recorded from the source in use.
        active = str(getattr(store, "active_id", "") or "")
        return source.id == (active or "-")

    def _sa_playlist(self, source: sa.Source) -> dict | None:
        store = getattr(self, "playlist_store", None)
        pl = store.get(source.id) if store is not None else None
        if pl is None:
            self._show_toast(tr("sa_source_gone", source=source.name), 4000)
        return pl

    def _sa_still_allowed(self, hit: sa.Hit | None = None) -> bool:
        """The results were found for whoever uses the window now and the
        sources' rules as they are (a profile switched, the lock shut, a
        category hidden since: found again, nothing acted on). A guide that
        came in or changed since is a programme's alone: a channel, a film
        or a series picked (*hit*) is acted on as it is."""
        now = self._sa_result_key() if self._sa_made_for is not None else None
        if self._sa_made_for is not None and self._sa_made_for != now:
            if (hit is not None and hit.group != "programmes" and now is not None
                    and self._sa_made_for[0] == now[0]):
                return True
            page = self._search_page
            if page is not None:
                page.show_results(None, keep_place=False)
                self._sa_query(page.query())
            return False
        return True

    def _search_rules_check(self) -> None:
        """The lists were shown anew (the lock shut or opened, a category
        hidden or locked): the page on screen found again at once if its
        results were made otherwise - locked rows off the screen too."""
        if self._sa_made_for is not None and self._search_page_visible():
            self._sa_still_allowed()

    def _sa_activate(self, hit: sa.Hit) -> None:
        if not self._sa_still_allowed(hit):
            return
        now = time.time()
        if hit.group == "programmes" and hit.later(now):
            self._sa_remind(hit, toggle=True)
        elif hit.group in ("channels", "programmes"):
            self._sa_play_channel(hit)
        elif hit.group == "movies":
            self._sa_play_movie(hit)
        elif hit.group == "series":
            self._sa_open_series(hit)

    @from_pane
    def _sa_play_channel(self, hit: sa.Hit) -> None:
        """The channel live in the docked player; the page stays."""
        if self._sa_is_active(hit.source):
            self.play_live_channel(hit.row)
            return
        pl = self._sa_playlist(hit.source)
        if pl is None:
            return
        self._play_channel_elsewhere(pl, hit.row)

    def _play_channel_elsewhere(self, pl: dict, row: dict, client: Any = None) -> None:
        """Channel *row* of source *pl* (not the one in use) played without
        switching to it: its address asked for off the window's thread (a
        portal's create_link, a box's lists), then the window's path.
        *client*: the one it has for that source already (playing_source)."""
        self._sa_play_gen += 1
        # (The two generations: another hit asked for since, or anything
        # started or stopped since - failover's moves on with each.)
        gen = (self._sa_play_gen, self._failover_gen)
        client = client or self._sa_store().client(pl)
        fmt = self.settings.value("stream_format", "ts")
        self._set_status(tr("status_loading_content"))
        run_async(self.pool, partial(ss.play_address, client, row, fmt),
                  partial(self._sa_address_in, gen, pl, row),
                  partial(self._sa_address_failed, gen, row))

    @from_pane
    def _sa_address_in(self, gen: tuple, pl: dict, row: dict, url: str) -> None:
        if gen != (self._sa_play_gen, self._failover_gen):
            return                      # something else was chosen meanwhile
        if not url:
            self._sa_address_failed(gen, row, "no address")
            return
        if not self._lock_may("live", row, source=pl):
            return
        log.info("search: %s from another source", for_log(row.get("name")))
        before = getattr(self, "_last_playback", None)
        kept = (self._failover_source, self._failover_url, self._failover_named,
                self._failover_row, self._failover_key)
        self._play_other_source(pl, row, url)
        if getattr(self, "_last_playback", None) is before:
            # Not played (a recording's question answered Keep watching,
            # the VPN guard, a box's tuners): what plays keeps its own
            # source's options and is counted against its own account.
            (self._failover_source, self._failover_url, self._failover_named,
             self._failover_row, self._failover_key) = kept
            store = getattr(self, "playlist_store", None)
            nerd.set_source(kept[0] if kept[0] is not None
                            else store.active() if store is not None else None)

    def _sa_address_failed(self, gen: tuple, row: dict, err: Any = None) -> None:
        if gen != (self._sa_play_gen, self._failover_gen):
            return
        log.info("search: no address for %s: %s", for_log(row.get("name")), err)
        self._set_status(tr("sa_no_address", name=str(row.get("name") or "")), error=True)

    def _sa_on_source(self, source: sa.Source, then) -> None:
        """*then* with *source* in use: at once when it is, else once it is
        switched to (the page and its results stay)."""
        if self._sa_is_active(source):
            then()
            return
        pl = self._sa_playlist(source)
        if pl is None:
            return
        self._sa_switch_gen += 1
        gen = self._sa_switch_gen
        self._show_toast(tr("sa_switching", source=source.name), 3000)
        self.switch_playlist(str(pl["id"]), then=partial(self._sa_switched, gen, then))

    def _sa_switched(self, gen: int, then) -> None:
        if gen == self._sa_switch_gen:
            then()

    def _sa_play_movie(self, hit: sa.Hit) -> None:
        self._sa_on_source(hit.source, partial(self._sa_movie_if_still, self._failover_gen,
                                               hit.row))

    def _sa_movie_if_still(self, started: int, row: dict) -> None:
        """The film, unless something was played or stopped while its
        source was switched to (failover's generation moved on)."""
        if started == self._failover_gen:
            self._sa_movie_here(row)

    @from_pane
    def _sa_movie_here(self, row: dict) -> None:
        """A film of the source in use, in the docked player - with the
        usual resume question; the page stays."""
        sid, ext = row.get("stream_id"), row.get("container_extension")
        if sid is None:
            return
        if self._links_later(partial(self._sa_vod_url, sid, ext),
                             partial(self._sa_movie_here, row)):
            return
        url = self._sa_vod_url(sid, ext)
        if not url:
            self._set_status(tr("sa_no_address", name=str(row.get("name") or "")), error=True)
            return
        self._current_key = self._item_key(row)
        self._start_playback(url, row.get("name") or row.get("title") or "dopeIPTV",
                             row.get("stream_icon") or row.get("cover"),
                             self._item_key(row), "movie", item=row)
        # The column under the video: the film that plays, with its Download.
        self._show_detail_elsewhere(row, "vod", ask=not privacy.private())

    def _sa_vod_url(self, sid: Any, ext: Any) -> str:
        return self.client.vod_url(sid, ext) or ""

    def _sa_open_series(self, hit: sa.Hit) -> None:
        self._sa_on_source(hit.source, partial(self._sa_series_here, hit.row))

    def _sa_series_here(self, row: dict) -> None:
        """The series' page; its Back comes to this page again."""
        self._open_series_page(row, from_search=True)

    # -- a programme later: remind, record --------------------------------------------

    def _sa_reminder_store(self, source: sa.Source):
        """The reminders of *source*: the window's for the source in use,
        else that source's own (they fire whichever is in use)."""
        if self._sa_is_active(source):
            return getattr(self, "reminders", None)
        from ..services.reminders import ReminderStore
        return ReminderStore(self._own(self.settings), source.id)

    def _sa_remind(self, hit: sa.Hit, toggle: bool = True) -> None:
        """A reminder for the programme - said so; given again (*toggle*),
        taken away."""
        p, ch = hit.programme, hit.row
        if p is None or ch.get("stream_id") is None:
            return
        if not self._sa_is_active(hit.source) and self._sa_playlist(hit.source) is None:
            return                      # its source was removed since
        rem = self._sa_reminder_store(hit.source)
        if rem is None:
            return
        title = str(p.get("title") or ch.get("name") or "")
        if rem.has(ch.get("stream_id"), p["start_timestamp"]):
            if not toggle:
                return
            rem.remove(ch.get("stream_id"), p["start_timestamp"])
            self._show_toast(tr("sa_reminder_removed", title=title), 4000)
        elif rem is getattr(self, "reminders", None):
            self._add_reminder(ch, p)
        else:
            rem.add(ch, title, p["start_timestamp"], stop=p.get("stop_timestamp"))
            self._show_toast(tr("reminder_set", title=title), 4000)
        page = self._search_page
        if page is not None:
            page.view.viewport().update()

    def _sa_reminded(self, hit: sa.Hit) -> bool:
        rem = self._sa_reminder_store(hit.source)
        p = hit.programme
        return bool(rem is not None and p is not None
                    and rem.has(hit.row.get("stream_id"), p["start_timestamp"]))

    def _sa_record(self, hit: sa.Hit) -> None:
        """The programme recorded: the source in use's as the guide does it;
        another source's (only one to come) as a recording that asks that
        source for its address when it starts."""
        p, ch = hit.programme, hit.row
        if p is None or ch.get("stream_id") is None:
            return
        if self._sa_is_active(hit.source):
            self._record_programme(ch, {"title": p.get("title")},
                                   p["start_timestamp"], p["stop_timestamp"])
            return
        pl = self._sa_playlist(hit.source)
        if pl is None or not self._lock_may("live", ch, source=pl) \
                or not self._within_storage_cap():
            return
        from ..core import series_rules
        from ..core.recording import RecordingManager
        before, after = series_rules.padding(self.settings)
        start, stop = series_rules.padded(p["start_timestamp"], p["stop_timestamp"],
                                          before, after, time.time())
        pid = str(pl.get("id") or "")
        extra = {"source": pid, "source_kind": str(pl.get("kind") or "xtream"),
                 RecordingManager.LATER: {"source": pid, "stream_id": ch["stream_id"]},
                 "stream_key": series_rules.stream_key(ch),
                 "prog_start": p["start_timestamp"], "prog_stop": p["stop_timestamp"]}
        title = str(p.get("title") or ch.get("name") or "")
        self.rec.add_job("", title, start, stop, icon=ch.get("stream_icon"),
                         channel=str(ch.get("name") or ""), extra=extra)
        self._show_toast(tr("sa_recording_set", title=title, source=hit.source.name), 4000)

    # -- its menu -----------------------------------------------------------------------

    def _sa_menu(self, hit: sa.Hit, pos: QPoint) -> None:
        if not self._sa_still_allowed(hit):
            return
        menu = QMenu(self)
        now = time.time()
        here = self._sa_is_active(hit.source)
        if hit.group in ("channels", "programmes"):
            menu.addAction(tr("epg_play_channel"), partial(self._sa_play_channel, hit))
        if hit.group == "programmes" and hit.programme is not None:
            later = hit.later(now)
            if later or (here and hit.on_air(now)):
                menu.addAction(tr("rec_record_programme"), partial(self._sa_record, hit))
            if later:
                menu.addAction(tr("reminder_remove" if self._sa_reminded(hit)
                                  else "reminder_add"), partial(self._sa_remind, hit))
        elif hit.group == "channels" and here:
            on = self.favs.is_favorite(hit.row.get("stream_id"))
            menu.addAction(tr("ctx_remove_from_favorites" if on else "ctx_add_to_favorites"),
                           partial(self._sa_toggle_channel_fav, hit.row))
        elif hit.group == "movies":
            menu.addAction(tr("btn_play"), partial(self._sa_play_movie, hit))
            if here:
                on = self.movie_favs.is_favorite(hit.row.get("stream_id"))
                menu.addAction(tr("ctx_remove_from_favorites" if on else "ctx_add_to_favorites"),
                               partial(self._toggle_media_fav, hit.row, "movie", not on))
            self._dl_title_actions(menu, "movie", hit.row,
                                   source="" if here else hit.source.id)
        elif hit.group == "series":
            menu.addAction(tr("sa_open_series"), partial(self._sa_open_series, hit))
            if here:
                on = self.series_favs.is_favorite(hit.row.get("series_id"))
                menu.addAction(tr("ctx_remove_from_favorites" if on else "ctx_add_to_favorites"),
                               partial(self._toggle_media_fav, hit.row, "series", not on))
            self._dl_series_actions(menu, hit.row, "" if here else hit.source.id)
        if not here:
            menu.addSeparator()
            note = menu.addAction(tr("sa_from_source", source=hit.source.name))
            note.setEnabled(False)
        menu.exec(pos)
        menu.deleteLater()

    def _sa_toggle_channel_fav(self, row: dict) -> None:
        sid = row.get("stream_id")
        if sid is None:
            return
        if self.favs.is_favorite(sid):
            self.favs.remove(sid)
        else:
            keep = {k: row.get(k) for k in ("stream_id", "name", "stream_icon", "num",
                                            "epg_channel_id", "category_id", "tv_archive",
                                            "tv_archive_duration") if row.get(k) is not None}
            self.favs.add(FAV_DEFAULT_GROUP, keep)
        self.list_model.refresh_all()

    # -- theme and language -------------------------------------------------------------

    def _search_restyle(self) -> None:
        page = self._search_page
        if page is not None and not sip.isdeleted(page):
            page.restyle()
            page.retranslate()
            if page.results is not None:
                page.set_partial(self._sa_partial_text(page.results))


def _read_lists(store: ss.Sources, plan: ss.Plan) -> str:
    """(the page's worker) A source's lists."""
    store.catalogue(plan)
    return plan.source.id


def _read_guide(store: ss.Sources, plan: ss.Plan) -> str:
    """(the page's worker) A source's guide week, over its lists."""
    store.guide(plan, store.catalogue(plan))
    return plan.source.id
