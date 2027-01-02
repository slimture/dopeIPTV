"""The detail column under the video (MainWindow mixin): what it shows for
the row picked - its form (mw_detail_media.py: a film, a series, an
episode; mw_detail_channel.py: a live channel; or the box beside the poster
for a station, music and a recording), the poster, the provider's details
and TMDB's, a channel's programmes - and the cast's titles looked up in
the source for a cast member's page (mw_person.py).
"""

from __future__ import annotations

import os
import re
import time
import weakref
from datetime import datetime, timedelta

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu

from ..core import drawn_art
from ..core.log import log
from ..core.workers import run_async, tmdb_url_from_provider
from ..i18n import tr
from ..providers.client import b64, catalogue, epg_times
from . import genre_colours, playing_source
from .detail_channel import LOGO
from .detail_media import POSTER
from .theme import P


#: Rows let go at once past which what malloc holds free is handed back.
TRIM_ROWS = 20_000


def _let_go_work() -> int:
    """(the pool) Every client's lists held for nothing let go
    (providers/client.let_go_lists) and, once many rows went, what malloc
    held of them handed back to the system (core/mem_report.trim)."""
    from ..providers.client import let_go_lists
    rows = let_go_lists()
    if rows >= TRIM_ROWS:
        from ..core import mem_report
        mem_report.trim()
    return rows

class _DetailMixin:
    """MainWindow mixin: the detail column - its forms, the poster, the
    details, a channel's programmes."""
    def _on_current_changed(self, current, _previous=None) -> None:
        it = (self.list_model.item_at(current.row())
              if current.isValid() else None)
        self._current_key = self._item_key(it)
        self._show_detail(it)

    #: The column drawn again for the row picked long ago: no preview.
    _detail_again = False

    def _detail_show_again(self, current) -> None:
        """The column for the row picked, drawn again (Settings changed what
        it shows): nothing is played for it, whatever Settings' "play as you
        select" says - only a row the person picks plays."""
        self._detail_again = True
        try:
            self._on_current_changed(current)
        finally:
            self._detail_again = False

    @staticmethod
    def _extending_selection() -> bool:
        """Ctrl/Shift held: the user is gathering rows (Ctrl/Shift-click,
        Shift+arrow), so landing on a channel must not start its preview.
        Explicit plays - Ctrl+arrow zapping - call play() themselves."""
        mods = QApplication.keyboardModifiers()
        return bool(mods & (Qt.KeyboardModifier.ControlModifier
                            | Qt.KeyboardModifier.ShiftModifier))

    POSTER_SIZE_LIVE = (112, 112)
    POSTER_SIZE_MEDIA = POSTER
    #: A series' page's pick the column shows - (episode or None for the
    #: series itself, series, local title or None, episode key) - so the
    #: poster's button plays what the column shows (mw_series_page).
    _detail_episode: tuple | None = None


    def _show_detail(self, it, as_mode: str | None = None, ask: bool = True) -> None:
        """The column under the video for *it*, the list's row picked.
        *as_mode*: the list mode it is shown as, whatever the list shows -
        Home's titles as History's rows (mw_mitt) -, nothing previewed then.
        *ask*: False for what plays privately - a channel's programmes from
        the guide in memory alone, the provider asked nothing."""
        mode = as_mode or self.mode
        self._detail_episode = None
        self._dl_detail_show(None)
        self.media_info.hide()
        self._current_epg = None
        self._tmdb_details = None
        self._dc_item = None
        self._dc_state = None
        self.prog_list.clear()
        if not it:
            # Nothing selected, but music is playing: keep showing the track
            # rather than an empty box. Browsing to another folder must not
            # make what you are listening to disappear.
            lp = getattr(self, "_last_playback", None) or {}
            playing = lp.get("item")
            if playing and (lp.get("kind") in ("radio", "podcast") or (
                    lp.get("kind") == "local" and not playing.get("_music")
                    and str(lp.get("url") or "").lower().endswith(
                        getattr(self, "AUDIO_EXTS", ())))):
                self._show_detail(playing)
                return
            # Nothing selected: leave the pane clean - no empty poster box and
            # no stray play button.
            self._detail_name = tr("detail_select_something")
            self._detail_set_mode("plain")
            self.d_logo.hide()
            self.play_mpv.hide()
            return
        # A partly-watched episode in Continue watching has no series_id of its
        # own to look up, so resolve its info from the stored series context.
        if it.get("_kind") == "episode" and it.get("_series_ctx"):
            self._show_continue_episode_detail(it)
            return
        name = self.channel_display_name(it)
        self._detail_name = name
        # History and Watch Later rows carry the original content kind
        # in "_kind"; a VOD or series shown from either view should still
        # resolve TMDB metadata + cover the same way the main Movies /
        # Series view does. History uses its own vocabulary
        # ("movie"/"episode"/"live") - normalise it to the vod/series
        # the detail panel and TMDB lookup speak.
        snap_kind = (it.get("_kind")
                     if (mode in ("history", "watchlist", "watched")
                         or (mode == "fav" and it.get("_kind")))
                     else None)
        snap_kind = {"movie": "vod", "episode": "series"}.get(
            snap_kind, snap_kind)
        # A local file that anchors as a released film (year/release tag)
        # gets the same TMDB-backed info panel as a streamed movie.
        if it.get("_kind") == "local" and not self._detail_is_music(it):
            # Films only. A track carries a year from its tags too, and
            # letting that count as "a released film" sent every song to
            # TMDB - which answered with whatever film shares the words.
            from .mw_local import _TAG
            if it.get("_episode_of"):
                # An episode: its show's details, never a film's that
                # shares the show's name (#67: "2007 · Music").
                snap_kind = "series"
            elif (it.get("_year")
                    or _TAG.search(it.get("_filename") or "")
                    or re.search(r"\((19|20)\d{2}\)", it.get("name") or "")):
                snap_kind = "vod"
        # In the Favorites view the content kind follows the selected
        # section, so a favourite movie/series gets the poster + info
        # panel just like it would in the Movies / Series views.
        ckind = as_mode or self._content_kind()
        media_kind = (
            "series" if self.series_ctx
            else "vod" if ckind == "vod"
            else "series" if ckind == "series"
            else snap_kind if snap_kind in ("vod", "series")
            else None)
        form = self._detail_form(it, media_kind, snap_kind, ckind, mode)
        self._detail_frame(form, name)
        # The home server's own file: its poster as the server gave it,
        # TMDB never asked about it.
        self._load_detail_poster(it, form == "media" and it.get("_kind") != "srvlib",
                                 media_kind)

        if it.get("_kind") in ("radio", "radiogroup", "web", "podcast", "podcast_ep"):
            # A station (what is on, where from, what it plays), a country
            # or a genre, a web stream: no guide, no TMDB (mw_radio).
            self._radio_show_detail(it)
            return
        if self._detail_is_music(it):
            self._show_music_detail(it, name)
            return
        if mode == "rec":
            self._show_rec_detail(it, name)
            return
        if form == "channel":
            self._dc_begin(it)
            if it.get("_xs"):
                # Another source's channel (Every source): its programmes
                # from its own guide, never the one in use's (mw_every_source).
                if as_mode is None:
                    self._xs_detail(it)
                else:
                    self._xs_listings(it)
                return
            if not ask:
                self._dc_ask = False
                self._show_epg(self._dc_guide_rows(it, time.time() - self._dc_since_today()),
                               self._item_key(it))
                return
            self._request_epg(it)
            # ...and the same auto-preview as the TV list - History's live
            # channels too (its films, episodes and recordings aren't
            # previewed).
            if (as_mode is None and self.player and self._autoplay_preview()
                    and self.playback_mode() == "embedded"
                    and not self._rmb_selecting and not self._detail_again
                    and not self._extending_selection()
                    and (it.get("stream_id") is not None or it.get("_url"))):
                self._preview_timer.start(350)
            return
        if form == "media":
            self._show_detail_media(it, media_kind)

    def _detail_is_music(self, it: dict) -> bool:
        return it.get("_kind") == "local" and str(
            it.get("_path") or "").lower().endswith(getattr(self, "AUDIO_EXTS", ()))

    def _detail_form(self, it: dict, media_kind, snap_kind, ckind,
                     mode: str | None = None) -> str:
        """Which form the column takes for *it*: "media" (a film, a series,
        an episode, a local film), "channel" (a live channel), "plain".
        *mode*: the list mode it is shown as (the list's own by default)."""
        mode = mode or self.mode
        if it.get("_kind") == "srvlib":
            # A file of the paired server's library: the film form, for its
            # Download button, where this computer may download it.
            return "media" if self._dl_srv_kind(it) else "plain"
        if it.get("_kind") in ("radio", "radiogroup", "web", "podcast", "podcast_ep") \
                or self._detail_is_music(it):
            return "plain"
        if mode == "rec":
            return "plain"
        if mode == "history" and snap_kind not in ("vod", "series"):
            return "channel" if snap_kind == "live" else "plain"
        if media_kind is not None:
            return "media"
        if ckind in ("live", "fav") and (it.get("stream_id") is not None or it.get("_xs")):
            return "channel"
        return "plain"

    def _detail_frame(self, form: str, name: str) -> None:
        """The column in *form*, the poster at its size there with its
        letter until its picture comes."""
        size = (POSTER if form == "media" else (LOGO, LOGO) if form == "channel"
                else self.POSTER_SIZE_LIVE)
        self.d_logo.setFixedSize(*size)
        self.d_logo.show()
        self.play_mpv.show()
        self._detail_set_mode(form)
        self._position_play_over_poster()
        self.d_logo.setPixmap(QPixmap())
        self.d_logo.setStyleSheet(self.PLACEHOLDER_LOGO_STYLE)
        self.d_logo.setText(str(name or "").strip()[:1].upper())

    def _show_rec_detail(self, it: dict, name: str) -> None:
        """A recording: its name, what its card says (channel, day, length,
        size), its frame, and the person's own words about it."""
        import html
        from .list_place import PlaceCard
        card = PlaceCard(title=name, data=it)
        self._rp_dress(card)
        lines = [f"<b>{html.escape(card.title)}</b>"] if card.title else []
        lines += [html.escape(x) for x in (card.line, str(it.get("_desc") or "").strip()) if x]
        self.media_plot.setTextFormat(Qt.TextFormat.RichText)
        self.media_plot.setText("<br>".join(lines).replace("\n", "<br>"))
        self.media_plot.setVisible(bool(lines))
        self.media_meta.setVisible(False)
        self.media_info.setVisible(bool(lines))
        if card.image and os.path.isabs(card.image):
            pm = QPixmap(card.image)
            if not pm.isNull():
                self._set_detail_logo(pm)

    def _show_music_detail(self, it: dict, name: str, tags: dict | None = None) -> None:
        """Music: TMDB is a film and TV database - it knows nothing about
        albums - so the panel is built from the folders the track sits in
        (…/Artist/Album/track) plus whatever cover art is there."""
        import html as _html
        import os as _os
        # Only read the file when the row does not already carry what
        # we need - the enrich pass has normally filled these in already -
        # and never on the window's thread: a tag read is a round trip over
        # SMB, and seconds from a disk that sleeps. What the folders say is
        # shown meanwhile.
        # A song of the home server's music has no file here: its row says
        # all there is, and its name's folders are no artist or album.
        away = bool(it.get("_srv_song"))
        if tags is None:
            tags = {}
            self._music_tags_of = it
            if not away and not (it.get("_artist") and it.get("_album")):
                self._music_tags_ask(it, name)
        d = "" if away else _os.path.dirname(it.get("_path") or "")
        artist = (it.get("_artist") or tags.get("artist")
                  or tags.get("albumartist")
                  or _os.path.basename(_os.path.dirname(d)))
        album = (it.get("_album") or tags.get("album")
                 or _os.path.basename(d))
        year = (tags.get("date") or "")[:4]
        if year:
            album = f"{album} ({year})"
        # The track itself first, in bold, then who and from what.
        title = (tags.get("title") or name or "").strip()
        head = f"<b>{_html.escape(title)}</b>" if title else ""
        rest = " · ".join(_html.escape(x) for x in (artist, album) if x)
        self.media_plot.setTextFormat(Qt.TextFormat.RichText)
        self.media_plot.setText("<br>".join(x for x in (head, rest) if x))
        self.media_plot.setVisible(bool(head or rest))
        self.media_meta.setVisible(False)
        self.media_info.setVisible(bool(head or rest))

    def _music_tags_ask(self, it: dict, name: str) -> None:
        """A song's own tags read, then its words shown again - while it is
        still the song the column shows."""
        from ..core.audiotags import read_tags
        key = self._current_key

        def still() -> bool:
            return self._music_tags_of is it and self._current_key == key

        def came(got) -> None:
            if got and got[0] and still():
                self._show_music_detail(it, name, got[0])
        run_async(self.pool, lambda: read_tags(it.get("_path") or "") if still() else None,
                  came, lambda _e: None)

    def _show_detail_media(self, it: dict, media_kind) -> None:
        """A film, a series, an episode of the list's series or a local
        film in the media form, its details asked for."""
        if self.series_ctx:
            info = it.get("info") if isinstance(it.get("info"), dict) else {}
            self._md_begin(it, "episode", self.series_ctx)
            self._md_from_info(info)
            if it.get("id") is not None:
                self._dl_detail_show(it, "episode", self.series_ctx)
            return
        if it.get("_kind") == "local":
            self._md_begin(it, "local")
            return
        if it.get("_kind") == "srvlib":
            self._md_begin(it, "local")
            self._dl_detail_show(it, self._dl_srv_kind(it))
            return
        # History rows carry the provider id under "_key" (not stream_id /
        # series_id): taken as the title's own, so its details, resume
        # point, download and favourite are the title's.
        id_key = "stream_id" if media_kind == "vod" else "series_id"
        mid = it.get(id_key)
        if mid is None and self.mode == "history":
            mid = it.get("_key")
        row = it if mid is None or it.get(id_key) is not None else {**it, id_key: mid}
        self._md_begin(row, media_kind)
        if mid is not None:
            self._request_media_info(media_kind, mid, self._current_key)
            if media_kind == "vod":
                self._dl_detail_show(row, "movie")

    def _show_detail_elsewhere(self, it: dict, kind: str, ask: bool = True) -> None:
        """A film or a series picked on a cast member's page (mw_person) or
        on Home (mw_mitt): the media form for it, whatever the list shows.
        *ask*: False for what plays privately - the provider's details only
        as already kept, nothing asked."""
        self._detail_episode = None
        self._dl_detail_show(None)
        self._current_epg = None
        self._tmdb_details = None
        self._dc_item = None
        self._dc_state = None
        self._current_key = self._item_key(it)
        name = str(it.get("name") or it.get("title") or "")
        self._detail_name = name
        self._detail_frame("media", name)
        self._load_detail_poster(it, True, kind, title=name)
        self._md_begin(it, kind, elsewhere=True)
        mid = it.get("stream_id" if kind == "vod" else "series_id")
        if mid is not None:
            if ask or (kind, mid) in (getattr(self, "_info_cache", None) or {}):
                self._request_media_info(kind, mid, self._current_key)
            if kind == "vod":
                self._dl_detail_show(it, "movie")
        self._apply_play_icon()

    # -- a film under way: Continue -------------------------------------------------

    def _detail_film_refresh(self) -> None:
        """The film shown again: a resume point kept or a film played to its
        end (the Movies place, after a playback)."""
        if self._detail_mode != "media" or self._md_kind != "vod" or not self._md_item:
            return
        try:
            self._md_film_state()
        except Exception:
            log.exception("detail: Continue not drawn again")

    def _detail_follow_episode(self, ep, key) -> None:
        """An episode started - from its series' page, Continue, the phone
        or the next one by itself: its series' poster and words under the
        video, the episode's name over them. The column follows the list's
        pick, and an episode is never that pick, so the poster stayed on
        the row picked before - the last TV channel - and its button would
        have started that channel. A row picked afterwards shows as ever."""
        series = self.series_ctx
        if not isinstance(ep, dict) or not series:
            return
        self._current_key = key
        # Another source's (switched since): its number says another series here.
        other = {"_elsewhere": True} if playing_source.of(self, ep) is not None else {}
        self._show_detail({**ep, "_kind": "episode", "_series_ctx": series, **other})
        self._detail_episode = (ep, dict(series), None, key)
        self._apply_play_icon()

    def _show_continue_episode_detail(self, it) -> None:
        """An episode - Continue watching's, a series' page's, or the
        series itself on its page: the series' poster and details with the
        episode's own words. ``_info_later``: the series' page asks its
        series_info itself, so nothing is asked twice."""
        ctx = it.get("_series_ctx") or {}
        self._detail_name = it.get("name") or it.get("title") or ""
        self._detail_frame("media", ctx.get("name") or self._detail_name)
        self._load_detail_poster(ctx, True, "series")
        self._md_begin(it, "episode", ctx)
        if it.get("_elsewhere"):
            return
        sid = ctx.get("series_id")
        if sid is not None and not it.get("_info_later"):
            self._request_media_info("series", sid, self._current_key)
        elif sid is not None:
            cached = (getattr(self, "_info_cache", None) or {}).get(("series", sid))
            if isinstance(cached, dict):
                self._md_from_info(cached)
        if it.get("id") is not None:
            self._dl_detail_show(it, "episode", ctx)

    @property
    def PLACEHOLDER_LOGO_STYLE(self) -> str:
        return (f"background:{P['sel']}; border-radius:18px; "
                "font-size:30px; font-weight:700;")

    def _set_detail_logo(self, pm) -> None:
        w, h = self.d_logo.width(), self.d_logo.height()
        tile = QPixmap(w, h)
        tile.fill(Qt.GlobalColor.transparent)
        p = QPainter(tile)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        s = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap((w - s.width()) // 2, (h - s.height()) // 2, s)
        p.end()
        self.d_logo.setStyleSheet("background:transparent;")
        self.d_logo.setText("")
        self.d_logo.setPixmap(tile)
        self.play_mpv.raise_()   # keep the play overlay above the poster art

    def _position_play_over_poster(self) -> None:
        """Size the play overlay to the poster (small on a channel logo, larger
        on a movie/series poster), centre it, and keep it on top."""
        b, d = self.play_mpv, self.d_logo
        side = max(26, min(46, round(d.width() * 0.30)))
        b.setFixedSize(side, side)
        # Always redraw: the glyph depends on whether *this* item is the one
        # playing (play / pause / stop), not just on the size.
        self._apply_play_icon(side)
        b.move((d.width() - side) // 2, (d.height() - side) // 2)
        b.raise_()

    def _media_title_for_tmdb(self, it) -> str:
        if self.series_ctx:
            return (self.series_ctx.get("name")
                    or self.series_ctx.get("title") or "")
        if it.get("_kind") == "local" and "_episode_of" in it:
            return str(it.get("_episode_of") or "")     # a local episode's show
        return it.get("name") or it.get("title") or ""

    def _load_detail_poster(self, it, is_media: bool,
                            kind: str | None = None, title: str | None = None) -> None:
        """The poster (or logo) for *it*: TMDB's for a title where TMDB is
        used, else the provider's. *title*: the name TMDB is asked by (a
        cast member's page's pick), else the row's or its series'."""
        raw_cover = it.get("stream_icon") or it.get("cover")
        # If the provider icon embeds a TMDB path, prefer the direct
        # image.tmdb.org URL - the panel's own proxy is often the one
        # that's 404ing/down. Same rewrite the list delegate uses.
        fallback_url = (None if getattr(getattr(self, "cover", None), "off", False)
                        else tmdb_url_from_provider(raw_cover)) or raw_cover
        key = self._current_key

        def logo(pm) -> None:
            # Only for the row still selected: an image arriving after the
            # user has arrowed on painted the previous row's art on this one.
            # A failed load (a null pixmap) keeps the placeholder letter.
            if key == self._current_key and pm is not None and not pm.isNull():
                self._set_detail_logo(pm)

        # A poster the app draws (the demo's films, core/drawn_art.py) is
        # the title's own: TMDB is not asked about it.
        if not (is_media and self.tmdb) or drawn_art.is_drawn(raw_cover):
            if fallback_url:
                self.poster_art.get(fallback_url, logo)
            return
        title = title or self._media_title_for_tmdb(it)
        if not title:
            if fallback_url:
                self.poster_art.get(fallback_url, logo)
            return
        kind = kind or ("vod" if self.mode == "vod" else "series")
        asked = (title, kind)

        def apply(details: dict) -> None:
            if key != self._current_key:
                return
            # The name and kind TMDB's answer is kept under (the trailer
            # asked by them: mw_detail_media._md_trailer).
            self._tmdb_asked = asked
            self._apply_media_card(details)
            url = details.get("poster_url") or fallback_url
            if url:
                self.poster_art.get(url, logo)

        details = self.tmdb.get_full(title, kind, apply)
        if details is not None:
            apply(details)
        elif fallback_url:
            self.poster_art.get(fallback_url, logo)

    def _apply_media_card(self, details: dict) -> None:
        """TMDB's answer for what the column shows (the media form's)."""
        self._tmdb_details = details
        if self._detail_mode == "media":
            self._md_from_tmdb(details)

    # -- cast: find an actor's other titles in this playlist -----------------------

    # Noise commonly appended to VOD titles by providers (movies especially:
    # "Inception (2010) 1080p", "EN| Inception MULTI"), which stopped them
    # from matching TMDB's clean title.
    _TITLE_BRACKETS = re.compile(r"[\(\[\{].*?[\)\]\}]")
    _TITLE_NOISE = re.compile(
        r"\b(19|20)\d{2}\b|\b(2160p|1080p|720p|480p|4k|uhd|fhd|hd|sd|hevc|"
        r"x26[45]|h26[45]|web[- ]?dl|webrip|bluray|bdrip|dvdrip|remux|imax|"
        r"multi|dual|vostfr|truefrench)\b", re.IGNORECASE)
    _TITLE_PREFIX = re.compile(r"^\s*[a-z]{2,4}\s*[|:\-]\s*", re.IGNORECASE)

    # Words a provider bolts onto the end of a title without changing WHICH
    # title it is. Anything else after a title means it is a different title
    # that merely starts the same way - "The Wall" is not "The Wall Street
    # Documentary" - which is how an actor ended up credited on films they
    # have nothing to do with.
    _TITLE_TAIL_NOISE = frozenset({
        "repack", "proper", "final", "extended", "theatrical", "remastered",
        "restored", "uncut", "uncensored", "unrated", "director", "directors",
        "cut", "edition", "version", "special", "collection", "complete",
        "subbed", "dubbed", "sub", "subs", "dub", "dubb", "textad",
        "swedish", "swe", "nordic", "danish", "norwegian", "finnish",
        "english", "eng", "german", "french", "spanish", "italian",
        "atmos", "dts", "ac3", "aac", "hdr", "hdr10", "sdr", "dv", "3d",
    })

    @classmethod
    def _normalize_title(cls, s: str) -> str:
        """A provider or TMDB title reduced to a comparable form: lowercased,
        bracketed and release-tag noise removed, punctuation turned into
        single spaces.

        Those spaces matter. They used to be stripped along with the
        punctuation, which turned the prefix rule in _find_playlist_matches
        into a substring test with no word boundaries at all - so a credit
        called "America" claimed every "American ..." title in the playlist,
        and a Swedish actor turned up in American documentaries."""
        s = (s or "").lower()
        s = cls._TITLE_BRACKETS.sub(" ", s)
        s = cls._TITLE_PREFIX.sub("", s)
        s = cls._TITLE_NOISE.sub(" ", s)
        s = "".join(c if c.isalnum() else " " for c in s)
        return " ".join(s.split())

    #: How long the actor lookup keeps the whole catalogue after it was last
    #: asked; then it is let go (_let_go_lists) - #57: 200,000 films held a
    #: quarter of a gigabyte to the end of the session.
    CATALOG_KEEP_S = 300.0

    def _ensure_full_catalog(self, callback) -> None:
        if self._full_catalog is not None:
            self._full_catalog_used = time.monotonic()
            callback(self._full_catalog)
            return

        norm = self._normalize_title
        client = self.client
        # Let go for nothing asking (_let_go_lists): read back from what the
        # source holds - its copy on disk, at least as new as the one let
        # go - not the whole catalogue asked of the provider again. A
        # Refresh or another source forgets it (_full_catalog_gone None).
        gone = getattr(self, "_full_catalog_gone", None)
        again = gone is not None and gone() is client

        def held(name: str) -> list | None:
            fn = getattr(client, name, None)
            got = fn() if again and callable(fn) else None
            return got[0] if got else None

        def fetch():
            vod = held("held_vod")
            if vod is None:
                vod = catalogue(client, "vod")
            series = held("held_series")
            if series is None:
                series = catalogue(client, "series")
            # Each title normalised once, here, for every cast member asked
            # about after: on the GUI thread, a big catalogue took a second.
            return [(it, kind, norm(it.get("name") or it.get("title") or ""))
                    for kind, rows in (("vod", vod), ("series", series))
                    for it in rows]

        def done(items):
            if getattr(self, "client", None) is client:
                self._full_catalog = items
                self._full_catalog_used = time.monotonic()
                self._full_catalog_gone = None
            else:
                items = []              # another source by now: not its titles
            callback(items)

        run_async(self.pool, fetch, done, lambda _e: callback([]))

    def _let_go_lists(self) -> None:
        """(the minute's tick) The actor lookup's catalogue let go once it
        was not asked for CATALOG_KEEP_S - only where the source reads it
        back from its copy on disk (a client that LETS_GO; a portal's would
        be paged through again) - then, on the pool, every list the clients
        hold for nothing (providers/client.let_go_lists), and what malloc
        held of them handed back. TV mode's search index the same way
        (tv_screens.SearchScreen.let_go)."""
        catalog, client = self._full_catalog, getattr(self, "client", None)
        if (catalog is not None
                and getattr(client, "LETS_GO", False)
                and time.monotonic() - getattr(self, "_full_catalog_used", 0.0)
                >= self.CATALOG_KEEP_S):
            # Freed on the pool, not here: a quarter of a million tuples.
            box = [catalog]
            self._full_catalog = None
            self._full_catalog_gone = weakref.ref(client)
            del catalog
            run_async(self.pool, box.clear, lambda _r: None, lambda _e: None)
        # TV mode's search holds every channel, film and series whole.
        page = getattr(self, "_tv_page", None)
        search = page.screens.get("search") if page is not None else None
        if search is not None:
            search.let_go(self.CATALOG_KEEP_S)
        run_async(self.pool, _let_go_work, lambda _r: None, lambda _e: None)

    def _title_matches(self, cnorm: str, norm_titles: set,
                       long_titles: list) -> bool:
        """Is the normalised provider title *cnorm* one of this person's
        credits? Exact match, or the credit followed only by junk the noise
        regex didn't know about ("Inception REPACK SWEDISH") - never a title
        that merely begins with the same words."""
        if cnorm in norm_titles:
            return True
        for t in long_titles:
            if not cnorm.startswith(t + " "):
                continue
            tail = cnorm[len(t):].split()
            if all(w in self._TITLE_TAIL_NOISE for w in tail):
                return True
        return False

    def _find_playlist_matches(self, titles: list[str], callback) -> None:
        norm_titles = {n for n in (self._normalize_title(t) for t in titles)
                       if n}
        # Only a reasonably long credit may match by prefix at all - a short
        # one carries too little signal to claim a longer provider title.
        long_titles = [t for t in norm_titles if len(t) >= 6]

        matches = self._title_matches

        def with_catalog(catalog):
            def find():
                return [(it, kind) for it, kind, cnorm in catalog
                        if cnorm and matches(cnorm, norm_titles, long_titles)]

            # The whole catalogue is gone through on a worker; only the few
            # matches come back to the GUI thread.
            run_async(self.pool, find,
                      lambda found: callback(
                          [(it, kind) for it, kind in found
                           if self._visible_catalog([it], kind)]),
                      lambda _e: callback([]))

        self._ensure_full_catalog(with_catalog)

    #: Rows picked closer together than this are run through (an arrow key
    #: held): only the one stopped on is asked about.
    EPG_REST_MS = 150
    _epg_picked_at = 0.0
    _epg_gen = 0

    def _request_epg(self, it=None) -> None:
        # An explicit *it* (a live channel tuned from Home) bypasses the
        # list-selection and mode checks: the caller knows it's live, and the
        # classic list may still be showing another mode/row at this point.
        explicit = it is not None
        if it is None and self._dc_item is not None and not self._dc_ask:
            # What plays privately: the guide in memory alone, here too.
            it = self._dc_item
            self._show_epg(self._dc_guide_rows(it, time.time() - self._dc_since_today()),
                           self._item_key(it))
            return
        if it is None:
            it = self._dc_item or self.list_model.item_at(self.listw.currentIndex().row())
        if not it or (self.series_ctx and not explicit and it is not self._dc_item):
            return
        # Live channels in the live/fav views, and live rows opened from History.
        is_live = (explicit or it is self._dc_item
                   or self._content_kind() in ("live", "fav")
                   or (self.mode == "history" and it.get("_kind") == "live"))
        if not is_live or it.get("_xs"):
            return
        sid = it.get("stream_id")   # may be None for a History row
        key = self._item_key(it)
        if self._dc_item is None or self._item_key(self._dc_item) != key:
            self._dc_begin(it)
        # The window owns the guide's load (and its loading strip): a guide
        # not in yet is loaded under its token - also when the lookup below
        # gets to the download first - and this panel is asked again then.
        ensure = getattr(self, "_ensure_xmltv_loaded", None)
        if ensure is not None:
            ensure()

        self._epg_gen += 1
        gen, client = self._epg_gen, self.client

        def past() -> bool:
            # Another row picked meanwhile: nothing asked for this one.
            # Nor another source's, where its number is another channel.
            return (gen != self._epg_gen or key != self._current_key
                    or client is not self.client)

        def fetch():
            # Many providers' short_epg returns only 2-3 entries even when the
            # downloaded XMLTV guide has the full schedule. Gather every source
            # and keep whichever has the most, so the panel isn't capped at a
            # couple of "next" entries. The provider sources need a stream_id
            # (absent on History rows); the XMLTV guide matches by name. The
            # day so far too, for the archive's programmes.
            candidates = []
            since = time.time() - self._dc_since_today()
            sources = [lambda: self._dc_guide_rows(it, since)]
            if sid is not None:
                sources = [lambda: client.short_epg(sid, 24),
                           lambda: client.epg_table(sid)] + sources
            for src in sources:
                if past():
                    return None
                try:
                    got = src()
                except Exception:
                    got = None
                if got:
                    candidates.append(got)
            return max(candidates, key=len) if candidates else []

        def ask() -> None:
            if not past():
                run_async(self.pool, fetch,
                          lambda e: None if e is None or past() else self._show_epg(e, key),
                          lambda _: None if past() else self._epg_error(key))

        # At once for a row picked by itself; while they are run through,
        # once the person stops - two requests for every row passed kept the
        # last one waiting for all of them.
        now = time.monotonic()
        run_through = now - self._epg_picked_at < self.EPG_REST_MS / 1000
        self._epg_picked_at = now
        if run_through:
            QTimer.singleShot(self.EPG_REST_MS, ask)
        else:
            ask()

    @staticmethod
    def _dc_since_today() -> float:
        """Seconds since this day began here."""
        now = datetime.now()
        return (now - now.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds()

    def _dc_guide_rows(self, it, since: float) -> list:
        """The guide's programmes for *it* from the day's start on: what it
        holds of earlier today and the next ones (``listings_for`` begins
        at what is on now)."""
        rows = list(self.xmltv.listings_for(it, limit=24) or [])
        earlier = getattr(self.xmltv, "programmes_in", None)
        if callable(earlier) and self._dc_archive_days(it):
            try:
                past = earlier(it, since, time.time()) or []
            except Exception:
                past = []
            seen = {(p.get("start_timestamp"), p.get("title")) for p in rows}
            rows = [p for p in past if (p.get("start_timestamp"), p.get("title")) not in seen] + rows
        return rows

    def _epg_error(self, key) -> None:
        if key != self._current_key:
            return
        self.channel_card.set_now(None)
        self.prog_list.set_note(tr("detail_epg_failed"))

    # -- movie/series info ---------------------------------------------------------

    def _request_media_info(self, kind: str, mid, key) -> None:
        cached = self._info_cache.get((kind, mid))
        if cached is not None:
            self._show_media_info(cached, key)
            return
        client = self.client
        if kind == "vod":
            fetch = lambda: (
                client.vod_info(mid) or {}).get("info") or {}
        else:
            fetch = lambda: (
                client.series_info(mid) or {}).get("info") or {}

        def done(info):
            if client is not self.client:
                return                  # its number is another title here
            if not isinstance(info, dict):
                info = {}
            # Kept only with something in it: an answer of nothing - a
            # panel's error, a busy moment - is asked again next time.
            if info:
                self._info_cache[(kind, mid)] = info
            # Keep the metadata cache bounded so a long browse doesn't hold
            # every title's info in RAM. A miss just refetches (a few ms), so
            # dropping the oldest entries has no visible effect. dicts preserve
            # insertion order, so the first key is the oldest.
            while len(self._info_cache) > 250:
                self._info_cache.pop(next(iter(self._info_cache)))
            self._show_media_info(info, key)

        run_async(self.pool, fetch, done, lambda _: None)

    def _show_media_info(self, info: dict, key) -> None:
        """The provider's details for the title the column still shows -
        words from outside, put in as plain text (mw_detail_media)."""
        if key != self._current_key or self._detail_mode != "media":
            return
        self._md_from_info(info if isinstance(info, dict) else {})

    EPG_UPCOMING_DEFAULT = 5
    EPG_UPCOMING_MIN = 1
    EPG_UPCOMING_MAX = 20

    def _epg_upcoming_count(self) -> int:
        """How many upcoming programmes the detail panel lists (user setting)."""
        try:
            n = int(self.settings.value(
                "epg_upcoming_count", self.EPG_UPCOMING_DEFAULT))
        except (TypeError, ValueError):
            n = self.EPG_UPCOMING_DEFAULT
        return max(self.EPG_UPCOMING_MIN, min(self.EPG_UPCOMING_MAX, n))

    def _show_epg(self, listings, key, delay_minutes: int | None = None) -> None:
        """A row's programmes under the video. *delay_minutes*: the guide
        offset their times take - another source's own (Every source:
        mw_every_source._xs_delay); the source in use's by default."""
        if key != self._current_key:
            return
        self._current_epg = None
        self._dc_rows = (listings, key, delay_minutes)
        now = datetime.now().astimezone()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        all_posts, upcoming, past = [], [], []
        current = None
        seen: set = set()
        shift = None if delay_minutes is None else timedelta(minutes=delay_minutes)
        for e in listings or []:
            raw_start, raw_stop = epg_times(e)
            if shift is None:
                start, stop = self._apply_epg_delay(raw_start), self._apply_epg_delay(raw_stop)
            elif shift:
                start = raw_start + shift if raw_start is not None else None
                stop = raw_stop + shift if raw_stop is not None else None
            else:
                start, stop = raw_start, raw_stop
            if e.get("_plain"):
                title, desc = (e.get("title") or "",
                               e.get("description") or "")
            else:
                title, desc = b64(e.get("title")), b64(e.get("description"))
            dedup_key = (int(start.timestamp()) if start else None,
                         title.strip().lower())
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            post = {"title": title, "desc": desc, "start": start, "stop": stop,
                    "raw_start": raw_start.timestamp() if raw_start else 0.0,
                    "raw_stop": raw_stop.timestamp() if raw_stop else 0.0}
            # What the guide says of it: its episode, New ("S2 E5 · New").
            facts = genre_colours.facts_words(e) if e.get("_plain") else ""
            if facts:
                post["facts"] = facts
            all_posts.append(post)
            if start and stop and start <= now < stop and not current:
                current = post
            elif start and now < start:
                upcoming.append(post)   # any future programme; sliced below
            elif start and stop and stop <= now and start >= midnight:
                past.append(post)
        upcoming.sort(key=lambda p: p["start"])
        past.sort(key=lambda p: p["start"], reverse=True)
        if not self._dc_archive_days(self._dc_item):
            past = []

        # The words over the picture are of what plays there: a channel only
        # picked in the list says nothing on them.
        plays = bool(self.player and self._playing_group == "live"
                     and self._playing_key is not None and str(key) == str(self._playing_key))
        if plays and not current and all_posts:
            # A gap in the guide: what ended is not on any more.
            self.player.set_overlay_info(self._detail_name)
        if current:
            self._current_epg = current
            if plays:
                info = (
                    f"{self._detail_name}\n"
                    f"{current['title'] or tr('detail_unknown_programme')}"
                    "   "
                    f"{current['start']:%H:%M}-{current['stop']:%H:%M}")
                nxt = upcoming[0] if upcoming else None
                if nxt:
                    info += "\n" + tr("detail_next_at",
                                       title=nxt["title"] or "?",
                                       time=f"{nxt['start']:%H:%M}")
                self.player.set_overlay_info(info)
        dated: list = []
        if not current and not upcoming:
            dated = sorted((p for p in all_posts if p["start"]), key=lambda p: p["start"])
        self._dc_show(current, upcoming, past, dated)

    # -- record / remind straight from a guide entry -------------------------

    def _epg_programme_menu(self, post, global_pos) -> None:
        """Right-click a programme (in the detail pane's guide) to record it or
        set a reminder - the same actions the middle list and grid offer."""
        it = self._dc_item or self.list_model.item_at(self.listw.currentIndex().row())
        if not it or it.get("stream_id") is None or it.get("_xs"):
            return
        start = post["start"].timestamp() if post.get("start") else 0.0
        stop = post["stop"].timestamp() if post.get("stop") else 0.0
        now = datetime.now().astimezone().timestamp()
        m = QMenu(self)
        if post.get("facts"):
            # What the guide says of it, read only, at the menu's head.
            head = m.addAction(str(post["facts"]).replace("&", "&&"))
            head.setEnabled(False)
            m.addSeparator()
        if stop > now:
            m.addAction(tr("rec_record_programme"),
                        lambda: self._record_programme(it, post, start, stop))
            self._box_record_action(m, it, post.get("title") or "", start, stop)
        if (post.get("title") or "").strip():
            m.addAction(tr("series_record_menu"),
                        lambda: self._record_series(it, post.get("title") or ""))
            m.addAction(tr("series_remind_menu"),
                        lambda: self._record_series(it, post.get("title") or "",
                                                    remind=True))
        rem = getattr(self, "reminders", None)
        if start > now and rem is not None:
            sid = it.get("stream_id")
            if rem.has(sid, start):
                m.addAction(tr("reminder_remove"),
                            lambda: rem.remove(sid, start))
            else:
                m.addAction(
                    tr("reminder_add"),
                    lambda: self._add_reminder(
                        it, {"title": post.get("title"),
                             "start_timestamp": start}))
        if not m.isEmpty():
            m.exec(global_pos)

    def _record_programme(self, ch, post, start_ts, stop_ts, *, extra: int = 0) -> None:
        if type(extra) is not int or not 0 <= extra <= 120:
            return
        if not self._lock_may("live", ch, self._item_key(ch)):
            return
        end = stop_ts + extra * 60
        # The local storage cap is this computer's: a programme the server
        # records is not held by it.
        takes = getattr(self, "_hs_takes", None)
        if not (callable(takes) and takes(str(self._rec_source().get("source") or ""))) \
                and not self._within_storage_cap():
            return
        from ..core import series_rules
        from ..core.recording import RecordingManager
        now = datetime.now().astimezone().timestamp()
        title = post.get("title") or ch.get("name") or "recording"
        # Settings > Recording's padding: started earlier, stopped later.
        before, after = series_rules.padding(self.settings)
        # A programme that's on the air right now records like "record this
        # channel": if you're watching it, _record_now captures the stream you
        # already pull (one connection) instead of opening a second - and it
        # offers the switch/background prompt otherwise. Only a genuinely future
        # programme becomes a scheduled job that opens a connection at air time.
        if start_ts - before * 60 <= now < stop_ts:
            minutes = max(1, int((end + after * 60 - now) // 60) + 1)
            self._record_now(ch, minutes, title_override=title)
            return
        if ch.get("stream_id") is None:
            return
        if not self._rec_private_ok():
            return

        def here() -> None:
            # A portal's link would be long dead by then: such a recording
            # asks for its address when it starts.
            url, extra = self._scheduled_address(ch)
            if not url and RecordingManager.LATER not in extra:
                return
            start, stop = series_rules.padded(start_ts, end, before, after, now)
            # The programme's own times and channel go with the job, so a
            # series rule knows this airing is recorded already.
            extra.update({"stream_key": series_rules.stream_key(ch),
                          "prog_start": start_ts, "prog_stop": stop_ts})
            self.rec.add_job(url, title, start, stop,
                             icon=ch.get("stream_icon"),
                             channel=self.channel_display_name(ch),
                             extra=extra)
        # Paired with a server at home that serves this source: it records
        # the programme, padded as its own settings say (mw_home_server).
        there = getattr(self, "_hs_record_programme", None)
        if callable(there) and there(ch, title, start_ts, end, here):
            return
        here()

    def _refresh_progress(self) -> None:
        """Each minute: what is on now, in the column and in the list's rows
        (the TV place's have a tick of their own, mw_place_tv)."""
        if self.mode in ("fav", "history") and self.listw.isVisible():
            self.listw.viewport().update()
        self._dc_tick()
