"""The detail column's film, series and episode part in the window
(``_DetailMediaMixin``; ui/detail_media.py draws it, mw_detail.py decides
what the column shows).

* ``_detail_set_mode``: which form the column has - "media" (a film, a
  series, an episode, a local film: ui/detail_media.MediaDetail), "channel"
  (a live channel: ui/detail_channel.py, mw_detail_channel.py) or "plain"
  (a station, music, a recording: the box beside the poster as before). The
  poster - the one label every picture path paints, with its play button -
  moves into the form shown.
* What the row, the provider's details (``_md_from_info``), TMDB
  (``_md_from_tmdb``), the resume point (``_md_progress``) and the download
  (``_md_download``) say, put in it: one rating - TMDB's, else the
  provider's -, the cast once - TMDB's with their photos, else the
  provider's names.
* What its actions do: Play / Continue / Pause decided as the poster's own
  button decides (``_overlay_state``), so what plays reads Pause; Continue
  goes on from where it stopped without the question; Download as the
  button under the poster did; Favorite and Watch later through the list's
  own paths; Cast; More - the list's own menu, or the series page's, with
  the title's trailer at its foot for a film or a series where TMDB knows
  one (``_md_menu_extras``, ``_md_trailer``: played through the web-stream
  path, mw_webstreams - never a primary button, nothing asked before it is
  chosen, none while the title plays privately, for a kids profile or with
  TMDB off); IMDb in the browser; a cast member's titles as a page in the
  middle pane (mw_person) - nothing plays by itself.
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QLocale, QPoint, Qt
from PyQt6.QtWidgets import QMenu

from ..core import film_view as fv
from ..core import offline, privacy
from ..core import series_view as sv
from ..core import tagless
from ..core.log import log
from ..core.stores import FAV_DEFAULT_GROUP
from ..i18n import tr
from .series_cards import minutes_text


def rating_words(value: float) -> str:
    """A rating out of ten as the app's language writes it ("7.4", "7,4")."""
    return QLocale().toString(float(value), "f", 1)


#: The kinds of row the form shows a favourite of, and the store it is in.
FAV_SECTION = {"vod": "movie", "series": "series"}


class _DetailMediaMixin:
    """MainWindow mixin: the column's film, series and episode form."""

    _detail_mode: str = "plain"
    #: What the media form shows: the row, its kind ("vod", "series",
    #: "episode", "local"), an episode's series.
    _md_item: dict | None = None
    _md_kind: str = ""
    _md_series: dict | None = None
    _md_rated: str = ""
    _md_cast_from: str = ""
    _md_resumable: bool = False
    #: Shown from elsewhere than the list - a cast member's page: its
    #: actions do not go through the list's row.
    _md_elsewhere: bool = False

    # -- the column's form ----------------------------------------------------------

    def _detail_set_mode(self, mode: str) -> None:
        """The column's form: "plain", "media" or "channel" - the poster
        moved into it, the other forms' parts out of sight."""
        md = getattr(self, "media_detail", None)
        card = getattr(self, "channel_card", None)
        if md is None or card is None:
            return
        if mode not in ("media", "channel"):
            mode = "plain"
        logo = self.d_logo
        if mode != self._detail_mode:
            for lay in (self._detail_left_col, md.art_lay, card.art_lay):
                lay.removeWidget(logo)
            if mode == "media":
                md.art_lay.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
            elif mode == "channel":
                card.art_lay.addWidget(logo, 0, Qt.AlignmentFlag.AlignCenter)
            else:
                self._detail_left_col.insertWidget(0, logo, 0, Qt.AlignmentFlag.AlignLeft)
        self._detail_mode = mode
        md.setVisible(mode == "media")
        card.setVisible(mode == "channel")
        self.prog_list.setVisible(mode == "channel")
        if mode != "plain":
            self.media_info.hide()
        # The poster's own button: in a channel's and the plain form always,
        # in a film's while the film is not what plays (_poster_button_sync).
        if mode == "media":
            self._poster_button_sync()

    # -- what it shows -------------------------------------------------------------

    def _md_begin(self, it: dict, kind: str, series: dict | None = None,
                  elsewhere: bool = False) -> None:
        """A film, a series, an episode or a local film shown: its words as
        far as the row has them and the actions it has; the rest comes in."""
        md = self.media_detail
        md.clear()
        # How the cast shows (Settings > Posters and info): photos, names, off.
        from .detail_media import CAST_KEY
        md.set_cast_look(str(self.settings.value(CAST_KEY, "photos") or "photos"))
        self._md_item, self._md_kind, self._md_series = it, kind, series
        self._md_rated, self._md_cast_from, self._md_resumable = "", "", False
        self._md_prog: tuple[float | None, str] = (None, "")
        self._md_was_playing = False
        self._md_elsewhere = elsewhere
        if kind == "episode" and series:
            title = str(series.get("name") or series.get("title") or "")
        else:
            title = str(self._detail_name or "")
        md.set_head(title, self._md_line({}), "")
        plot = it.get("_plot") if kind == "local" else None
        if isinstance(plot, str) and plot:
            md.set_plot(plot)         # its NFO's (ui/mw_local_nfo.py), over TMDB's
        self._md_rating_from(it, {})
        self._md_toggles()
        md.set_extra(cast=self._md_castable(it, kind),
                     more=kind in ("vod", "series", "episode", "local"))
        if kind == "vod":
            self._md_film_state()
        else:
            self._md_sync_primary()
        # TMDB's answer already in: the poster asks TMDB before the form
        # begins, and a title TMDB knew from before answers at once - the
        # clear above took its cast with their photos, its rating and IMDb,
        # and the provider's names alone stood in their place.
        td = getattr(self, "_tmdb_details", None)
        if isinstance(td, dict) and td:
            self._md_from_tmdb(td)

    def _md_film_state(self, sync: bool = True) -> None:
        """A film under way: how far it got, the minutes left, Continue."""
        it = self._md_item or {}
        pos, dur = self._film_progress(it)
        state = fv.primary(pos, dur, fv.minutes_of(it, dur_secs=dur))
        left = state.progress.minutes_left
        self._md_progress(state.progress.fraction if state.resume else None,
                          tr("home_min_left", n=left) if state.resume and left else "",
                          state.resume, sync)

    def _md_line(self, info: dict, tmdb: dict | None = None) -> str:
        """"2021 · 1 h 52 min · Drama" - an episode's "S2 E5 · Title ·
        45 min" - from the row, its details and TMDB's."""
        it, kind = self._md_item or {}, self._md_kind
        td = tmdb if tmdb is not None else (getattr(self, "_tmdb_details", None) or {})
        if kind == "episode":
            try:
                _series, words = self._episode_words(
                    str(it.get("name") or it.get("title") or ""), it, self._md_series or {})
            except Exception:
                words = ""
            mins = sv.minutes_of(it)
            return " · ".join(p for p in (words, minutes_text(mins) if mins else "") if p)
        year = fv.year_of(it, info, td)
        mins = fv.minutes_of(it, info, td) if kind != "series" else 0
        genre = str(info.get("genre") or td.get("genres") or it.get("genre") or "").strip()
        return " · ".join(p for p in (year, minutes_text(mins) if mins else "", genre) if p)

    def _md_rating_from(self, it: dict, info: dict) -> None:
        """The provider's rating, while TMDB's is not in (one rating only)."""
        if self._md_rated == "tmdb":
            return
        value = fv.rating_of(it, info)
        if value:
            self._md_rated = "provider"
            self.media_detail.set_rating(rating_words(value), "", tr("detail_rating_provider"))

    def _md_from_info(self, info: dict) -> None:
        """The provider's details in: the line, the director, the plot, the
        rating while TMDB's is not, the cast's names while TMDB has none."""
        md = self.media_detail
        if not isinstance(info, dict):
            info = {}
        td = getattr(self, "_tmdb_details", None) or {}
        md.set_line(self._md_line(info, td))
        director = str(info.get("director") or "").strip()
        md.set_director(f"{tr('detail_director')}: {director}" if director else "")
        plot = sv.plot_of(self._md_item or {}) if self._md_kind == "episode" else ""
        if not plot:
            plot = str(info.get("plot") or info.get("description") or td.get("overview") or "")
        plot = tagless.plain(plot).strip()
        if plot:
            md.set_plot(plot)
        self._md_rating_from(self._md_item or {}, info)
        if self._md_cast_from != "tmdb":
            names = str(info.get("cast") or info.get("actors") or "").strip()
            people = [(n.strip(), "", None, None) for n in names.split(",") if n.strip()]
            if people:
                self._md_cast_from = "provider"
                md.set_people(people[:12], None, self.tmdb is not None)

    def _md_from_tmdb(self, details: dict) -> None:
        """TMDB's answer in: its rating in place of the provider's, the IMDb
        link, the cast with their photos, the plot where the provider gave
        none."""
        md = self.media_detail
        rating = details.get("rating")
        try:
            value = float(rating) if rating else 0.0
        except (TypeError, ValueError):
            value = 0.0
        if 0 < value <= 10:
            md.set_rating(rating_words(value), "TMDB", tr("detail_rating_tmdb"))
            self._md_rated = "tmdb"
        md.set_imdb(self._md_imdb_id(details) is not None)
        cast = [c for c in details.get("cast") or [] if isinstance(c, dict) and c.get("name")]
        if cast:
            self._md_cast_from = "tmdb"
            md.set_people([(str(c.get("name") or ""), str(c.get("character") or ""),
                            c.get("profile_url"), c.get("person_id")) for c in cast],
                          getattr(self, "poster_art", None), self.tmdb is not None)
        if not md.plot.text() and details.get("overview"):
            md.set_plot(tagless.plain(str(details.get("overview"))).strip())
        if not md.line.text():
            md.set_line(self._md_line({}, details))

    @staticmethod
    def _md_imdb_id(details: dict) -> str | None:
        imdb = str((details or {}).get("imdb_id") or "")
        return imdb if imdb.startswith("tt") and imdb[2:].isdigit() else None

    def _md_progress(self, fraction: float | None, left: str, resumable: bool,
                     sync: bool = True) -> None:
        """How far it got (a film under way), and whether the primary
        action goes on from there - shown by _md_sync_primary, which leaves
        it out while the film plays."""
        self._md_resumable = resumable
        self._md_prog = (fraction, left)
        if sync:
            self._md_sync_primary()

    def _md_download(self, kind: str | None, fraction: float = 0.0, words: str = "",
                     state: str = "") -> None:
        """The download's own state on its button and in words beside the
        poster (mw_downloads)."""
        md = getattr(self, "media_detail", None)
        if md is None:
            return
        md.set_download(kind, fraction, words)
        md.set_state(state)

    def _md_series_row(self) -> dict | None:
        """An episode's series, where its favourite and watch later are
        kept - the row Favorite and Watch later act on, as on the series'
        own form; none for a local library's series."""
        if self._md_kind != "episode":
            return None
        series = self._md_series or {}
        if series.get("series_id") is None or series.get("_local"):
            return None
        return series

    def _md_castable(self, it: dict, kind: str) -> bool:
        """Cast for a film and an episode of a source, as on their menus -
        not for a series, a local file or the series' own form on its page."""
        if kind == "vod":
            return it.get("stream_id") is not None
        if kind == "episode":
            return (it.get("id") is not None and not it.get("_path")
                    and not (self._md_series or {}).get("_local"))
        return False

    def _md_toggles(self) -> None:
        """Favorite and Watch later as their stores have them now - a
        film's and a series'; an episode's are its series' (the form names
        the series), a local file has neither."""
        it, kind = self._md_item or {}, self._md_kind
        md = self.media_detail
        series = self._md_series_row()
        if series is not None:
            it, kind = series, "series"
        try:
            if kind == "vod" and it.get("stream_id") is not None:
                md.set_toggles(self.movie_favs.is_favorite(it.get("stream_id")),
                               self.is_on_watchlist(it, "vod"))
            elif kind == "series" and it.get("series_id") is not None:
                md.set_toggles(self.series_favs.is_favorite(it.get("series_id")),
                               self.is_on_watchlist(it, "series"))
            else:
                md.set_toggles(None, None)
        except Exception:
            log.exception("detail: favourite and watch later not read")
            md.set_toggles(None, None)

    def _md_sync_primary(self) -> None:
        """The primary action's words: Pause while this plays, Play while it
        is paused; else Continue (a film under way), Episodes (a series),
        Play."""
        md = getattr(self, "media_detail", None)
        if md is None or self._detail_mode != "media":
            return
        try:
            state = self._overlay_state()
        except Exception:
            state = "play"
        # How far it got, and the minutes left, only while the film is not
        # what plays: the player's own timeline says it then, and moves - the
        # bar here stood still under it. Left, how far it got now.
        plays = state in ("pause", "resume", "stop")
        if not plays and getattr(self, "_md_was_playing", False) and self._md_kind == "vod":
            self._md_film_state(sync=False)
        self._md_was_playing = plays
        fraction, left = getattr(self, "_md_prog", (None, ""))
        md.set_progress(None if plays else fraction, left)
        if state in ("pause", "stop"):
            md.set_primary("pause", tr("btn_pause"))
        elif state == "resume":
            md.set_primary("play", tr("btn_play"))
        elif self._md_kind == "series":
            md.set_primary("episodes", tr("sp_episodes"))
        elif self._md_resumable:
            md.set_primary("continue", tr("card_continue"))
        else:
            md.set_primary("play", tr("btn_play"))

    # -- what its actions do ---------------------------------------------------------

    def _md_primary(self) -> None:
        it, kind = self._md_item or {}, self._md_kind
        try:
            state = self._overlay_state()
            if state in ("pause", "resume", "stop"):
                self._play_overlay_clicked()
                return
            if self._mitt_detail_play(self._md_resumable):
                return                  # a title shown from Home: as Home plays it
            if kind == "series":
                self._open_series_page(it)
            elif kind == "vod" and self._md_resumable:
                pos, _dur = self._film_progress(it)
                self._film_play(it, pos if pos > 0 else None)
            elif kind == "vod" and self._md_elsewhere:
                self._film_play(it, None)
            else:
                self._play_overlay_clicked()
        except Exception:
            log.exception("detail: the primary action failed")
        self._apply_play_icon()

    def _md_favorite(self, on: bool) -> None:
        it, kind = self._md_item or {}, self._md_kind
        series = self._md_series_row()
        if series is not None:
            it, kind = series, "series"
        section = FAV_SECTION.get(kind)
        if section is None:
            return
        try:
            if on:
                self._fav_add_many(section, [it], FAV_DEFAULT_GROUP)
            else:
                self._fav_remove_many(section, [it])
        except Exception:
            log.exception("detail: favourite not changed")
        self._md_toggles()
        if series is not None:
            self._sp_refresh()          # the series' page's own buttons too

    def _md_later(self, on: bool) -> None:
        it, kind = self._md_item or {}, self._md_kind
        series = self._md_series_row()
        if series is not None:
            it, kind = series, "series"
        if kind not in FAV_SECTION:
            return
        try:
            if on:
                self._add_watchlist(it, kind, False)
            else:
                self._remove_watchlist(it, kind, False)
        except Exception:
            log.exception("detail: watch later not changed")
        self._md_toggles()
        if series is not None:
            self._sp_refresh()          # the series' page's own buttons too

    def _md_cast(self) -> None:
        it = self._md_item
        if not isinstance(it, dict):
            return
        if self._md_kind != "episode":
            self._open_cast_dialog(it)
            return
        # An episode as its menu casts it: its series the context.
        ep = {k: v for k, v in it.items() if k not in ("_series_ctx", "_info_later")}
        saved = self.series_ctx
        self.series_ctx = self._md_series
        try:
            self._open_cast_dialog(ep)
        finally:
            self.series_ctx = saved

    def _md_more(self, at: QPoint) -> None:
        """The list's own menu for what the column shows - from a series'
        page the page's own (an episode's, the series') - and from a cast
        member's page what can be done from there."""
        it, kind = self._md_item or {}, self._md_kind
        shown = getattr(self, "_detail_episode", None)
        if shown is not None and self._series_page_showing():
            ep = shown[0]
            if ep is not None:
                self._sp_episode_menu(ep, at)
            else:
                self._sp_more_menu(at)
            return
        if self._mitt_detail_menu(at):
            return                      # a title shown from Home: Home's own menu
        # The menu shown from here gets what only the form offers at its
        # foot (_md_menu_extras): the trailer.
        self._md_menu_open = True
        try:
            if self._md_elsewhere:
                self._md_menu_elsewhere(it, kind, at)
                return
            row = -1
            idx = self.listw.currentIndex()
            if idx.isValid() and str(self._item_key(self.list_model.item_at(idx.row()))) \
                    == str(self._item_key(it)):
                row = idx.row()
            self._context_menu(None, item=it, row=row, at=at)
        finally:
            self._md_menu_open = False

    def _md_menu_extras(self, m: QMenu) -> None:
        """(a menu about to show) What the form's More adds to the list's or
        the series page's menu - nothing for a menu opened elsewhere."""
        if not getattr(self, "_md_menu_open", False):
            return
        if self._md_trailer_offered():
            m.addSeparator()
            m.addAction(tr("detail_trailer"), self._md_trailer)

    def _md_trailer_title(self) -> str:
        """The title TMDB was asked about for what the form shows."""
        td = getattr(self, "_tmdb_details", None) or {}
        return str(td.get("title") or self._detail_name or "")

    def _md_trailer_offered(self) -> bool:
        """Whether More offers the trailer: a film or a series TMDB found,
        whose answer names a trailer (or, cached before it named one, may) -
        never for a kids profile (no web page plays there), with TMDB off,
        or for a title playing privately (nothing asked about it)."""
        if self._md_kind not in ("vod", "series") or self.tmdb is None:
            return False
        td = getattr(self, "_tmdb_details", None)
        if not isinstance(td, dict) or not isinstance(td.get("tmdb_id"), int):
            return False
        if "trailer" in td and not td.get("trailer"):
            return False
        kids = getattr(self, "_profile_kids", None)
        if callable(kids) and kids():
            return False
        names = {self._md_trailer_title(), str(self._detail_name or "")}
        return not any(privacy.title_private(n) for n in names if n)

    def _md_trailer(self) -> None:
        """The trailer chosen: offline mode refuses it as it refuses a web
        page; else its YouTube page played in the app's player through the
        web-stream path - TMDB asked for it first only for a title cached
        before its details named it."""
        if offline.on():
            self._offline_refused("a web page")
            return
        td = getattr(self, "_tmdb_details", None) or {}
        title = self._md_trailer_title()
        kind = self._md_kind
        key = td.get("trailer")
        if isinstance(key, str) and key:
            self._play_trailer(key, title)
            return

        def got(found: str | None, wanted: Any = td) -> None:
            if found:
                if wanted is getattr(self, "_tmdb_details", None):
                    wanted["trailer"] = found
                self._play_trailer(found, title)
            else:
                self._show_toast(tr("detail_trailer_none"), 4000)

        # By the name and kind TMDB's answer is kept under (_load_detail_poster).
        asked = getattr(self, "_tmdb_asked", None) or (title, kind)
        tmdb = self.tmdb
        if tmdb is None or not tmdb.trailer_for(asked[0], asked[1], got):
            self._show_toast(tr("detail_trailer_none"), 4000)

    def _play_trailer(self, key: str, title: str) -> None:
        """A trailer's YouTube page in the app's player (mw_webstreams):
        named after its title, never offered to be kept as a web address."""
        from ..providers.metadata import trailer_url
        url = trailer_url(key)
        if url is None:
            return
        name = f"{title} · {tr('detail_trailer')}" if title else tr("detail_trailer")
        log.info("detail: a trailer played through the web-stream path")
        self._play_web(url, name, {"url": url, "name": name, "_kind": "web", "_key": url,
                                   "_named": True, "_trailer": True})

    def _md_menu_elsewhere(self, it: dict, kind: str, at: QPoint) -> None:
        """A film or a series shown from a cast member's page: play or open
        it, cast a film - the list's menu would act on the list's mode."""
        m = QMenu(self)
        if kind == "vod":
            m.addAction(tr("btn_play"), lambda: self._film_play(it, None))
            m.addAction(tr("ctx_cast_to_chromecast"), lambda: self._open_cast_dialog(it))
        elif kind == "series":
            m.addAction(tr("sp_episodes"), lambda: self._open_series_page(it))
        self._md_menu_extras(m)
        if not m.isEmpty():
            m.exec(at)

    def _md_imdb(self) -> None:
        imdb = self._md_imdb_id(getattr(self, "_tmdb_details", None) or {})
        if imdb is None:
            return
        from ..core.xdg import open_url
        open_url(f"https://www.imdb.com/title/{imdb}/")

    def _md_person(self, name: str, person_id: Any) -> None:
        """A cast member clicked: their titles at the source, as a page."""
        if name:
            self._open_person_page(name, person_id)
