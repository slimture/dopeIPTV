"""MainWindow mixin: podcasts, a list of the Radio place (its left column's
Podcasts - drawn by ui/mw_place_radio.py as the place's other lists).

The podcasts subscribed to as the list; the box over it searches Apple's
podcast directory for the words typed (only then, only those words, a
moment after typing rests: providers/podcasts.search) in the store of the
country beside it - picked there (``_podcast_country_menu``: Automatic
follows the system's country), the household's, never in Settings -;
"Add by address…"
in the place's ⋯ takes a feed's own address. A podcast opened reads its
feed on the pool (kept for the session a while, ``FEED_KEEP_S``) and lists
its episodes, the newest first, each with its date, length and how far it
got or that it was played; Back goes out again.

An episode plays in the app's player as music does (the visualiser, the
equaliser), from where it got to without the question
(``_sp_take_start``'s once - the playback path's own way for that), as no
source's (main_window: kind "podcast"). How far it got is kept as it stops
(``_podcast_save_position``, from ``_save_resume_position``) and played at
its end (``_podcast_ended``) - nothing of a private playback
(privacy.playback_private). Offline mode asks nothing and plays nothing.
"""

from __future__ import annotations

import time
from functools import lru_cache, partial
from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QMenu

from ..core import offline
from ..core.log import log
from ..core.privacy import for_log, playback_private
from ..core.workers import run_async
from ..i18n import tr
from .mw_radio import PODCASTS

#: A feed read again no sooner than this in one session (Refresh asks now).
FEED_KEEP_S = 30 * 60
FEEDS_KEPT = 20
#: Typing rests this long before Apple is asked.
SEARCH_WAIT_MS = 700


def _date_words(ts: float) -> str:
    if ts <= 0:
        return ""
    from datetime import datetime
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""                   # a date this system's clock cannot say


def sub_row(d: dict) -> dict:
    """A subscription as the list's row. Its picture's address was kept in
    the settings - from another run, or a backup put back -, so it is
    judged again before the list fetches it: never at home for a podcast
    that is not the person's own at home, and its name an outsider's for
    this run too (providers/podcasts.picture)."""
    from ..providers import podcasts as pc
    feed = str(d.get("feed") or "")
    home_ok = d.get("own") is True and pc.home_feed(feed)
    return {**d, "stream_icon": pc.picture(d.get("stream_icon"), home_ok),
            "_kind": "podcast", "_key": "podcast:feed:" + pc.feed_id(feed),
            "_sub": d.get("author") or ""}


def _minutes(seconds: float) -> int:
    return max(1, round(seconds / 60))


@lru_cache(maxsize=1)
def country_names() -> dict[str, str]:
    """The countries Apple's directory has a store for, by their code, as
    Qt names them (core/podcasts.STORES)."""
    from PyQt6.QtCore import QLocale

    from ..core.podcasts import STORES
    names: dict[str, str] = {}
    for territory in QLocale.Country:
        code = (QLocale.territoryToCode(territory) or "").upper()
        if code in STORES and code not in names:
            names[code] = QLocale.territoryToString(territory)
    return names


def system_country() -> str:
    """The system's country, as its locale says it ("SE"), or ""."""
    from PyQt6.QtCore import QLocale
    try:
        return (QLocale.territoryToCode(QLocale.system().territory()) or "").upper()
    except Exception:
        return ""


def ep_row(feed, ep, home_ok: bool) -> dict:
    """An episode of *feed* as the lists keep it - how far it got left to
    its line (``_podcast_ep_line``, read where the store is: the window's
    thread). The phone remote lists the same rows (mw_phone_browse)."""
    return {"_kind": "podcast_ep", "_key": ep.key, "name": ep.title, "url": ep.url,
            "stream_icon": ep.image or feed.image, "feed": feed.url, "podcast": feed.title,
            "duration": ep.duration, "published": ep.published, "_desc": ep.desc,
            "_home_ok": home_ok}


def ep_facts(published: float, duration: float) -> list[str]:
    """An episode's date and length, as its line begins."""
    return [_date_words(published), tr("opt_minutes", n=_minutes(duration)) if duration else ""]


class _PodcastsMixin:
    """MainWindow mixin: the Podcasts list of the Radio place."""

    _podcast_store = None
    _podcast_open: dict | None = None
    _podcast_query = ""
    _podcast_results: list | None = None
    _podcast_gen = 0
    _podcast_timer: QTimer | None = None
    _podcast_feeds: dict | None = None

    def _podcasts(self):
        """The profile's podcasts (core/podcasts.py), read once - again for
        another profile (mw_profiles' rebuild drops it)."""
        if self._podcast_store is None:
            from ..core.podcasts import PodcastStore
            self._podcast_store = PodcastStore(self._own(self.settings))
        return self._podcast_store

    def _podcast_profile_changed(self) -> None:
        self._podcast_store = None
        self._podcast_open = None
        self._podcast_results = None
        self._podcast_query = ""

    # -- the country of the directory searched -------------------------------------------------

    def _podcast_country(self) -> str:
        """The store the search asks: the country picked, else the
        system's, else none (core/podcasts.country_for)."""
        from ..core.podcasts import chosen_country, country_for
        return country_for(chosen_country(self.settings), system_country())

    def _podcast_country_words(self) -> tuple[str, str]:
        """(the code on the button, what it says in full)."""
        from ..core.podcasts import chosen_country
        code = self._podcast_country()
        name = country_names().get(code, code)
        if not chosen_country(self.settings):
            name = tr("podcast_country_auto", name=name) if code else tr("podcast_country_any")
        return code or "–", tr("podcast_country_tip", name=name)

    def _podcast_country_menu(self, m: QMenu) -> None:
        """The countries beside the search: Automatic (the system's), then
        each store's, by name, its flag beside it."""
        from PyQt6.QtGui import QIcon

        from ..core.podcasts import chosen_country
        from .radio_place import flag_path
        chosen = chosen_country(self.settings)
        names = country_names()
        system = system_country()
        auto = m.addAction(tr("podcast_country_auto", name=names[system]) if system in names
                           else tr("podcast_country_any"))
        auto.setCheckable(True)
        auto.setChecked(not chosen)
        auto.triggered.connect(partial(self._podcast_set_country, ""))
        m.addSeparator()
        for code, name in sorted(names.items(), key=lambda kv: kv[1].casefold()):
            act = m.addAction(name)
            flag = flag_path(code)
            if flag:
                act.setIcon(QIcon(flag))
            act.setCheckable(True)
            act.setChecked(code == chosen)
            act.triggered.connect(partial(self._podcast_set_country, code))

    def _podcast_set_country(self, code: str, _checked: bool = False) -> None:
        """A country picked (or Automatic): kept for the household, and
        what is typed searched again in its store."""
        from ..core.podcasts import COUNTRY_KEY, store_code
        self.settings.setValue(COUNTRY_KEY, store_code(code))
        self._podcast_results = None
        if self._podcast_in_list() and self._podcast_open is None and self._podcast_query:
            self._podcast_query = ""
            self._apply_filter()                # _podcast_search_hook asks again
            if self._podcast_timer is not None and self._podcast_timer.isActive():
                self._podcast_timer.stop()
                self._podcast_search_now()
        if getattr(self, "_place_radio_active", lambda: False)():
            self._rap_head()                    # the code on its button

    def _podcast_in_list(self) -> bool:
        return self.mode == "radio" and getattr(self, "_current_cat", None) == PODCASTS

    # -- the list: subscriptions, a search, a podcast's episodes ------------------------------

    def _podcast_sub_rows(self) -> list[dict]:
        return [sub_row(d) for d in self._podcasts().subscriptions()]

    @staticmethod
    def _podcast_key(feed: str) -> str:
        from ..providers.podcasts import feed_id
        return "podcast:feed:" + feed_id(feed)

    def _podcast_load(self, restoring: bool = False) -> None:
        """Podcasts picked in the left column: a podcast opened before
        (coming back), else the subscriptions or what was searched."""
        self.back_btn.hide()
        self._radio_loading = self._radio_error = False
        if restoring and self._podcast_open is not None:
            self._podcast_open_feed(self._podcast_open)
            return
        self._podcast_open = None
        self._apply_filter()            # _podcast_search_hook draws it

    def _podcast_search_hook(self) -> bool:
        """The box over the list: under Podcasts it asks Apple for the
        words typed (a moment after typing rests); with fewer than two
        letters the subscriptions. True when it took the box; in a podcast
        opened it filters the episodes as every list does."""
        if self._podcast_open is not None:
            return False
        text = self.search.text().strip()
        if len(text) < 2:
            self._podcast_query = ""
            self._podcast_results = None
            if self._podcast_timer is not None:
                self._podcast_timer.stop()
            self._render_rows(self._podcast_sub_rows(), "radio", tr("podcast_none_yet"))
            return True
        if text == self._podcast_query and self._podcast_results is not None:
            self._render_rows(list(self._podcast_results), "radio", tr("podcast_search_none"))
            return True
        self._podcast_query = text
        self._podcast_results = None
        if self._podcast_timer is None:
            self._podcast_timer = QTimer(self)
            self._podcast_timer.setSingleShot(True)
            self._podcast_timer.setInterval(SEARCH_WAIT_MS)
            self._podcast_timer.timeout.connect(self._podcast_search_now)
        self._podcast_timer.start()
        return True

    def _podcast_search_now(self) -> None:
        text = self._podcast_query
        if not text or not self._podcast_in_list() or self._podcast_open is not None:
            return
        if offline.on():
            self._radio_error = True
            self._render_rows([], "radio", tr("offline_radio"))
            return
        from ..providers import podcasts as pc
        self._podcast_gen += 1
        gen = self._podcast_gen
        self._radio_loading = True
        self._show_busy(tr("podcast_searching"))
        run_async(self.pool, partial(pc.search, text, self._podcast_country()),
                  partial(self._podcast_found, gen, text), partial(self._podcast_failed, gen))

    def _podcast_found(self, gen: int, text: str, found) -> None:
        if gen != self._podcast_gen or not self._podcast_in_list() or text != self._podcast_query:
            return
        self._hide_busy()
        self._radio_loading = self._radio_error = False
        rows = []
        for p in found or []:
            row = p.row()
            row["_sub"] = " · ".join(x for x in (row.get("author"), row.get("genre")) if x)
            rows.append(row)
        self._podcast_results = rows
        self._render_rows(list(rows), "radio", tr("podcast_search_none"))
        getattr(self, "_place_radio_refresh", lambda: None)()

    def _podcast_failed(self, gen: int, msg) -> None:
        if gen != self._podcast_gen or not self._podcast_in_list():
            return
        log.info("podcast: %s", str(msg)[:200])
        self._hide_busy()
        self._radio_loading, self._radio_error = False, True
        self._render_rows([], "radio", tr("podcast_unreachable"))
        getattr(self, "_place_radio_refresh", lambda: None)()

    # -- a podcast opened ------------------------------------------------------------------------

    def _podcast_open_feed(self, row: dict, fresh: bool = False) -> None:
        """A podcast's episodes, its feed read on the pool (kept a while)."""
        from ..providers import podcasts as pc
        feed = str(row.get("feed") or "")
        if not feed:
            return
        self._podcast_open = dict(row)
        self.back_btn.setText("<-  " + tr("btn_back"))
        self.back_btn.show()
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self._sync_search_hint()
        self._podcast_gen += 1
        gen = self._podcast_gen
        feeds = self._podcast_feeds if self._podcast_feeds is not None else {}
        self._podcast_feeds = feeds
        kept = feeds.get(feed)
        if kept is not None and not fresh and time.monotonic() - kept[0] < FEED_KEEP_S:
            self._podcast_feed_in(gen, row, kept[1])
            return
        if offline.on():
            self._radio_error = True
            self.all_items = []
            self._apply_filter()
            return
        own = row.get("own") is True
        home_ok = own and pc.home_feed(feed)
        if own:
            from ..core import dest_guard
            dest_guard.note_own(feed)       # the person's own address
        self.all_items = []
        self._apply_filter()
        self._radio_loading, self._radio_error = True, False
        self._show_busy(tr("podcast_reading"))
        run_async(self.pool, partial(pc.fetch_feed, feed, home_ok),
                  partial(self._podcast_feed_read, gen, row),
                  partial(self._podcast_feed_failed, gen))

    def _podcast_feed_read(self, gen: int, row: dict, feed) -> None:
        feeds = self._podcast_feeds if self._podcast_feeds is not None else {}
        feeds[feed.url] = (time.monotonic(), feed)
        while len(feeds) > FEEDS_KEPT:
            feeds.pop(min(feeds, key=lambda k: feeds[k][0]))
        self._podcast_feeds = feeds
        self._podcast_feed_in(gen, row, feed)

    def _podcast_feed_in(self, gen: int, row: dict, feed) -> None:
        if gen != self._podcast_gen or not self._podcast_in_list() or self._podcast_open is None:
            return
        self._hide_busy()
        self._radio_loading = self._radio_error = False
        home_ok = row.get("own") is True and self._podcast_home(feed.url)
        self._podcast_open = {**row, "name": feed.title or row.get("name"),
                              "stream_icon": row.get("stream_icon") or feed.image,
                              "_desc": feed.desc, "_home_ok": home_ok}
        self.all_items = [self._podcast_ep_row(feed, ep, home_ok) for ep in feed.episodes]
        self._apply_filter()
        getattr(self, "_place_radio_refresh", lambda: None)()

    @staticmethod
    def _podcast_home(url: str) -> bool:
        from ..providers.podcasts import home_feed
        return home_feed(url)

    def _podcast_feed_failed(self, gen: int, msg) -> None:
        if gen != self._podcast_gen or not self._podcast_in_list():
            return
        log.info("podcast: feed not read: %s", str(msg)[:200])
        self._hide_busy()
        self._radio_loading, self._radio_error = False, True
        self.all_items = []
        self._apply_filter()
        self._set_status(tr("podcast_feed_failed"), error=True)

    def _podcast_ep_row(self, feed, ep, home_ok: bool) -> dict:
        return {**ep_row(feed, ep, home_ok),
                "_sub": self._podcast_ep_line(ep.key, ep.published, ep.duration)}

    def _podcast_ep_line(self, key: str, published: float, duration: float) -> str:
        pos, length, played = self._podcasts().progress(key)
        length = length or duration
        state = ""
        if played:
            state = tr("podcast_played")
        elif pos > 0 and length > pos:
            state = tr("home_min_left", n=_minutes(length - pos))
        parts = [*ep_facts(published, duration), state]
        return " · ".join(p for p in parts if p)

    def _podcast_refresh_lines(self) -> None:
        """How far each episode got, said again (one stopped, one played)."""
        if not self._podcast_in_list() or self._podcast_open is None:
            return
        for it in self.all_items or []:
            if it.get("_kind") == "podcast_ep":
                it["_sub"] = self._podcast_ep_line(it["_key"], it.get("published") or 0,
                                                   it.get("duration") or 0)
        self.list_model.refresh_all()
        getattr(self, "_place_radio_refresh", lambda: None)()

    def _podcast_up(self) -> bool:
        """Back out of a podcast opened. False when none was."""
        if self._podcast_open is None:
            return False
        key = self._podcast_key(str(self._podcast_open.get("feed") or ""))
        self._podcast_open = None
        self._podcast_gen += 1
        self.back_btn.hide()
        self._pending_jump_key = key
        QTimer.singleShot(8000, self._clear_pending_jump)
        self._sync_search_hint()
        self._apply_filter()
        return True

    # -- what a row does ------------------------------------------------------------------------

    def _podcast_activate(self, it: dict, player=None, external: bool = False) -> None:
        if it.get("_kind") == "podcast":
            self._podcast_open_feed(it)
            return
        self._podcast_play(it, player, external)

    def _podcast_play(self, it: dict, player=None, external: bool = False) -> bool:
        """An episode played - in the app's player from where it got to (the
        phone remote's too, mw_phone_browse). True only when it really
        started: not for a play the path turned back (a question answered
        no, a kids profile, offline mode)."""
        from ..core.names import collapse_repeats
        from ..providers import podcasts as pc
        url, key = str(it.get("url") or ""), str(it.get("_key") or "")
        if not url or not key.startswith("podcast:"):
            return False
        why = pc.refusal(url, it.get("_home_ok") is True)
        if why:
            log.info("podcast: an episode's address refused (%s)", why)
            self._set_status(tr("podcast_play_failed"), error=True)
            return False
        title = collapse_repeats(" · ".join(x for x in (str(it.get("podcast") or ""),
                                                        str(it.get("name") or "")) if x)) or url
        if external or player == "vlc":
            from ..media.players import launch_player
            if not self._kids_may_play("podcast", it):
                return False
            launch_player(player or "mpv", url, title, self)
            return True
        pos = self._podcasts().position(key)
        if pos > 0:
            # From where it got to, without the question: the playback
            # path's own once-only start (mw_series_page._sp_take_start).
            self._sp_start_once = (key, pos)
        before = getattr(self, "_last_playback", None)
        try:
            self._start_playback(url, title, it.get("stream_icon"), key, "podcast",
                                 record=False, item={**it})
        finally:
            # Not started after all (a question answered no, a kids
            # profile): the place is not left for whatever plays next.
            self._sp_start_once = None
        # Started: the path noted this very playback anew (_play_note).
        now = getattr(self, "_last_playback", None)
        if now is before or not isinstance(now, dict) or now.get("key") != key:
            return False
        log.info("podcast: playing %s", for_log(title))
        return True

    def _podcast_jump(self, key: Any) -> bool:
        """(the jump to what plays, mw_pane_follow) The episode that plays:
        Radio's Podcasts with its podcast's episodes opened again - the
        feed as kept, else read again - and the episode picked once they are
        in (_pending_jump_key). False when it names no feed, or Podcasts is
        not offered (a kids profile)."""
        lp = getattr(self, "_last_playback", None) or {}
        item = lp.get("item") if isinstance(lp.get("item"), dict) else {}
        feed = str(item.get("feed") or "")
        if lp.get("kind") != "podcast" or not feed or self._profile_kids():
            return False
        row = next((r for r in self._podcast_sub_rows() if r.get("feed") == feed), None) or {
            "feed": feed, "name": str(item.get("podcast") or ""),
            "stream_icon": str(item.get("stream_icon") or "")}
        self._pending_jump_key = str(key)
        QTimer.singleShot(8000, self._clear_pending_jump)
        self._podcast_open = dict(row)
        self._radio_group = None
        self._last_cat["radio"] = PODCASTS
        if self.mode != "radio":
            self.switch_mode("radio")       # its categories open the podcast again
            return True
        at = next((i for i in range(self.cat_list.count())
                   if self.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == PODCASTS), -1)
        if at < 0:
            return False
        self._radio_restoring = True
        if self.cat_list.currentRow() == at:
            self._load_radio_items(PODCASTS)
        else:
            self.cat_list.setCurrentRow(at)
        return True

    def _podcast_save_position(self) -> None:
        """_save_resume_position: how far the episode playing got - nothing
        of a private playback."""
        lp = getattr(self, "_last_playback", None) or {}
        key = getattr(self, "_playing_key", None)
        if lp.get("kind") != "podcast" or not key or self.player is None \
                or not self.player.current_url or playback_private("podcast", key):
            return
        self._podcasts().record(str(key), self.player.playback_position() or 0.0,
                                self.player.playback_duration() or 0.0)
        QTimer.singleShot(0, self._podcast_refresh_lines)

    def _podcast_ended(self) -> None:
        """An episode played to its end: played - not one played privately."""
        lp = getattr(self, "_last_playback", None) or {}
        key = str(lp.get("key") or "")
        if lp.get("kind") == "podcast" and key and not playback_private("podcast", key):
            self._podcasts().mark(key, True)
        self._podcast_refresh_lines()

    # -- subscribing ------------------------------------------------------------------------------

    def _podcast_toggle_sub(self, it: dict) -> None:
        store = self._podcasts()
        feed = str(it.get("feed") or "")
        if store.is_subscribed(feed):
            store.unsubscribe(feed)
        else:
            store.subscribe({**it, "name": it.get("podcast") if it.get("_kind") == "podcast_ep"
                             else it.get("name")})
        if self._podcast_in_list() and self._podcast_open is None and not self._podcast_query:
            self._apply_filter()
        getattr(self, "_place_radio_refresh", lambda: None)()

    def _podcast_add_by_address(self) -> None:
        """A podcast by its feed's address, typed: read once to know it is
        one, then subscribed and opened."""
        from . import message_box
        from ..providers import podcasts as pc
        text, ok = message_box.get_text(self, tr("podcast_add"), tr("podcast_add_prompt"))
        if not ok:
            return
        feed = pc.address(str(text or "").strip())
        if not feed:
            message_box.warning(self, tr("podcast_add"), tr("podcast_bad_address"))
            return
        if offline.on():
            message_box.information(self, tr("podcast_add"), tr("offline_radio"))
            return
        from ..core import dest_guard
        dest_guard.note_own(feed)
        home_ok = pc.home_feed(feed)
        self._show_busy(tr("podcast_reading"))

        def done(f) -> None:
            self._hide_busy()
            row = pc.Podcast(f.url, f.title, f.author, f.image, own=True).row()
            self._podcasts().subscribe(row)
            feeds = self._podcast_feeds if self._podcast_feeds is not None else {}
            feeds[f.url] = (time.monotonic(), f)
            self._podcast_feeds = feeds
            if self._podcast_in_list():
                self._podcast_open_feed(row)

        def failed(msg) -> None:
            self._hide_busy()
            log.info("podcast: an address that gave no podcast: %s", str(msg)[:200])
            message_box.warning(self, tr("podcast_add"), tr("podcast_feed_failed"))
        run_async(self.pool, partial(pc.fetch_feed, feed, home_ok), done, failed)

    def _podcast_context_menu(self, it: dict, at) -> None:
        m = QMenu(self)
        store = self._podcasts()
        if it.get("_kind") == "podcast":
            m.addAction(tr("ctx_open"), partial(self._podcast_open_feed, it))
        else:
            m.addAction(tr("btn_play"), partial(self._podcast_play, it))
            ext = m.addMenu(tr("ctx_open_externally"))
            ext.addAction("mpv", partial(self._podcast_play, it, "mpv", True))
            ext.addAction("VLC", partial(self._podcast_play, it, "vlc", True))
            played = store.played(str(it.get("_key") or ""))
            m.addAction(tr("podcast_mark_unplayed") if played else tr("podcast_mark_played"),
                        partial(self._podcast_mark, it, not played))
        m.addSeparator()
        subbed = store.is_subscribed(str(it.get("feed") or ""))
        m.addAction(tr("podcast_unsubscribe") if subbed else tr("podcast_subscribe"),
                    partial(self._podcast_toggle_sub, it))
        m.exec(at)

    def _podcast_mark(self, it: dict, played: bool) -> None:
        self._podcasts().mark(str(it.get("_key") or ""), played)
        self._podcast_refresh_lines()

    def _podcast_more_menu(self, m: QMenu) -> None:
        """The place's ⋯ under Podcasts: add one by its address; in a
        podcast opened, subscribe or not and read it again."""
        m.addAction(tr("podcast_add"), self._podcast_add_by_address)
        cur = self._podcast_open
        if cur is not None:
            subbed = self._podcasts().is_subscribed(str(cur.get("feed") or ""))
            m.addAction(tr("podcast_unsubscribe") if subbed else tr("podcast_subscribe"),
                        partial(self._podcast_toggle_sub, cur))
            m.addAction(tr("podcast_refresh"), lambda: self._podcast_open_feed(cur, fresh=True))

    def _podcast_show_detail(self, it: dict) -> None:
        """The detail panel for a podcast or an episode: its words, plain."""
        text = str(it.get("_desc") or (self._podcast_open or {}).get("_desc") or "")
        head = " · ".join(x for x in (str(it.get("podcast") or it.get("author") or ""),
                                      str(it.get("_sub") or "")) if x)
        self.media_plot.setTextFormat(Qt.TextFormat.PlainText)     # a feed's words
        self.media_plot.setText("\n\n".join(x for x in (head, text) if x))
        self.media_plot.setVisible(bool(head or text))
        self.media_meta.setVisible(False)
        self.media_info.setVisible(bool(head or text))
