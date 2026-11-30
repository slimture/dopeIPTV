"""Extracted from main_window.py (mixin); MainWindow inherits this.

Verbatim move - self.* access and behaviour unchanged.
"""

from __future__ import annotations

import html
import re
import time
import weakref
from ..providers.client import b64, epg_times
from ..i18n import tr
from .theme import ACCENT, P
from .widgets import _ClickableWidget, plain_text
from ..core import film_view as fv
from ..core import drawn_art, mem_report, tagless
from ..core.log import log, redact_url
from ..core.privacy import for_log
from ..core.workers import run_async, tmdb_url_from_provider
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import QApplication, QDialog,QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QVBoxLayout, QWidget
from datetime import datetime, timedelta



#: Rows let go at once past which what malloc holds free is handed back.
TRIM_ROWS = 20_000


def _let_go_work() -> int:
    """(the pool) Every client's lists held for nothing let go
    (providers/client.let_go_lists) and, once many rows went, what malloc
    held of them handed back to the system (core/mem_report.trim)."""
    from ..providers.client import let_go_lists
    rows = let_go_lists()
    if rows >= TRIM_ROWS:
        mem_report.trim()
    return rows

class _DetailMixin:
    """MainWindow mixin: the detail panel (poster, metadata, cast) and the EPG now/next panel."""
    def _on_current_changed(self, current, _previous=None) -> None:
        it = (self.list_model.item_at(current.row())
              if current.isValid() else None)
        self._current_key = self._item_key(it)
        self._show_detail(it)

    @staticmethod
    def _extending_selection() -> bool:
        """Ctrl/Shift held: the user is gathering rows (Ctrl/Shift-click,
        Shift+arrow), so landing on a channel must not start its preview.
        Explicit plays - Ctrl+arrow zapping - call play() themselves."""
        mods = QApplication.keyboardModifiers()
        return bool(mods & (Qt.KeyboardModifier.ControlModifier
                            | Qt.KeyboardModifier.ShiftModifier))

    POSTER_SIZE_LIVE = (112, 112)
    POSTER_SIZE_MEDIA = (170, 255)
    #: A series' page's pick the column shows - (episode or None for the
    #: series itself, series, local title or None, episode key) - so the
    #: poster's button plays what the column shows (mw_series_page).
    _detail_episode: tuple | None = None

    def _show_detail(self, it) -> None:
        self._detail_episode = None
        self._detail_film_continue(None)
        self._dl_detail_show(None)
        self.now_card.hide()
        self.media_info.hide()
        self.media_rating_lbl.hide()
        self._clear_cast_row()
        self._clear_epg_rows()
        self._current_epg = None
        self._tmdb_details = None
        if not it:
            # Nothing selected, but music is playing: keep showing the track
            # rather than an empty box. Browsing to another folder must not
            # make what you are listening to disappear.
            lp = getattr(self, "_last_playback", None) or {}
            playing = lp.get("item")
            if playing and (lp.get("kind") == "radio" or (
                    lp.get("kind") == "local"
                    and str(lp.get("url") or "").lower().endswith(
                        getattr(self, "AUDIO_EXTS", ())))):
                self._show_detail(playing)
                return
            # Nothing selected: leave the pane clean - no empty poster box and
            # no stray play button.
            self._detail_name = tr("detail_select_something")
            self.d_logo.hide()
            self.play_mpv.hide()
            return
        # A partly-watched episode in Continue watching has no series_id of its
        # own to look up, so resolve its info from the stored series context.
        if it.get("_kind") == "episode" and it.get("_series_ctx"):
            self._show_continue_episode_detail(it)
            return
        self.d_logo.show()
        self.play_mpv.show()
        name = self.channel_display_name(it)
        self._detail_name = name
        # History and Watch Later rows carry the original content kind
        # in "_kind"; a VOD or series shown from either view should still
        # resolve TMDB metadata + cover the same way the main Movies /
        # Series view does. History uses its own vocabulary
        # ("movie"/"episode"/"live") - normalise it to the vod/series
        # the detail panel and TMDB lookup speak.
        snap_kind = (it.get("_kind")
                     if (self.mode in ("history", "watchlist", "watched")
                         or (self.mode == "fav" and it.get("_kind")))
                     else None)
        snap_kind = {"movie": "vod", "episode": "series"}.get(
            snap_kind, snap_kind)
        # A local file that anchors as a released film (year/release tag)
        # gets the same TMDB-backed info panel as a streamed movie.
        if it.get("_kind") == "local" and not str(
                it.get("_path") or "").lower().endswith(
                    getattr(self, "AUDIO_EXTS", ())):
            # Films only. A track carries a year from its tags too, and
            # letting that count as "a released film" sent every song to
            # TMDB - which answered with whatever film shares the words.
            from .mw_local import _TAG
            import re as _re
            if (it.get("_year")
                    or _TAG.search(it.get("_filename") or "")
                    or _re.search(r"\((19|20)\d{2}\)",
                                  it.get("name") or "")):
                snap_kind = "vod"
        # In the Favorites view the content kind follows the selected
        # section, so a favourite movie/series gets the poster + info
        # panel just like it would in the Movies / Series views.
        ckind = self._content_kind()
        media_kind = (
            "series" if self.series_ctx
            else "vod" if ckind == "vod"
            else "series" if ckind == "series"
            else snap_kind if snap_kind in ("vod", "series")
            else None)
        is_media = media_kind is not None
        poster_size = (self.POSTER_SIZE_MEDIA if is_media
                       else self.POSTER_SIZE_LIVE)
        self.d_logo.setFixedSize(*poster_size)
        self._position_play_over_poster()
        if is_media:
            # A floor, not a cap: short blurbs still line up with the
            # poster's bottom, a long synopsis grows the box and the
            # column scrolls - instead of a scrollbar inside a scrollbar.
            self.media_info.setMinimumHeight(self.POSTER_SIZE_MEDIA[1])
        self.d_logo.setPixmap(QPixmap())
        self.d_logo.setStyleSheet(self.PLACEHOLDER_LOGO_STYLE)
        self.d_logo.setText(name.strip()[:1].upper())
        self._load_detail_poster(it, is_media, media_kind)

        if it.get("_kind") in ("radio", "radiogroup", "web"):
            # A station (what is on, where from, what it plays), a country
            # or a genre, a web stream: no guide, no TMDB (mw_radio).
            self._radio_show_detail(it)
            return

        if it.get("_kind") == "local" and str(
                it.get("_path") or "").lower().endswith(
                    getattr(self, "AUDIO_EXTS", ())):
            # Music: TMDB is a film and TV database - it knows nothing about
            # albums - so the panel is built from the folders the track sits
            # in (…/Artist/Album/track) plus whatever cover art is there.
            import html as _html
            import os as _os

            # Only read the file when the row does not already carry what
            # we need. This runs on the UI thread on every selection, and a
            # tag read is a round trip over SMB - the enrich pass has
            # normally filled these in already, so paying for it again on
            # each arrow-key press is what made clicking around feel slow.
            tags = {}
            if not (it.get("_artist") and it.get("_album")):
                from ..core.audiotags import read_tags
                tags = read_tags(it.get("_path") or "")[0]
            d = _os.path.dirname(it.get("_path") or "")
            artist = (it.get("_artist") or tags.get("artist")
                      or tags.get("albumartist")
                      or _os.path.basename(_os.path.dirname(d)))
            album = (it.get("_album") or tags.get("album")
                     or _os.path.basename(d))
            year = (tags.get("date") or "")[:4]
            if year:
                album = f"{album} ({year})"
            # The panel never printed the track itself - only artist and
            # album - so "what is playing" was missing from the one place
            # it matters. Title first, in bold, then who and from what.
            title = (tags.get("title") or name or "").strip()
            head = f"<b>{_html.escape(title)}</b>" if title else ""
            rest = " · ".join(_html.escape(x) for x in (artist, album) if x)
            self.media_plot.setTextFormat(Qt.TextFormat.RichText)
            self.media_plot.setText(
                "<br>".join(x for x in (head, rest) if x))
            self.media_plot.setVisible(bool(head or rest))
            self.media_meta.setVisible(False)
            self.media_info.setVisible(bool(head or rest))
            return

        if self.mode == "rec":
            # Show the user-entered description (if any) in the info panel.
            desc = (it.get("_desc") or "").strip()
            self.media_plot.setTextFormat(Qt.TextFormat.PlainText)
            self.media_plot.setText(desc)
            self.media_plot.setVisible(bool(desc))
            self.media_meta.setVisible(False)
            self.media_info.setVisible(bool(desc))
            return

        if self.mode == "history" and snap_kind not in ("vod", "series"):
            # A live channel opened from History still gets its programme guide
            # (like the live view); recording history rows have only artwork.
            if snap_kind == "live":
                self._request_epg(it)
                # ...and the same auto-preview as the TV list, so arrowing
                # through History previews live channels too (movies/episodes/
                # recordings there aren't previewed).
                if (self.player and self._autoplay_preview()
                        and self.playback_mode() == "embedded"
                        and not self._rmb_selecting
                        and not self._extending_selection()
                        and (it.get("stream_id") is not None
                             or it.get("_url"))):
                    self._preview_timer.start(350)
            return

        if self.series_ctx:
            info = (it.get("info")
                    if isinstance(it.get("info"), dict) else {})
            self._show_media_info(info, self._current_key)
            if it.get("id") is not None:
                self._dl_detail_show(it, "episode", self.series_ctx)
        elif ckind in ("live", "fav"):
            if it.get("stream_id") is not None:
                self._request_epg(it)
                if (self.player and self._autoplay_preview()
                        and self.playback_mode() == "embedded"
                        and not self._rmb_selecting
                        and not self._extending_selection()):
                    self._preview_timer.start(350)
            elif it.get("_xs"):
                # Another source's channel (Every source): its programmes
                # from its own guide, never the one in use's (mw_every_source).
                self._xs_detail(it)
        # In History / Watch Later, defer to the snapshot's _kind so
        # a movie row fetches movie info and a series row fetches
        # series info - same as the main Movies / Series views.
        # History rows carry the provider id under "_key" (not
        # stream_id/series_id), so fall back to that - this is what
        # makes the plot/genre/cast panel fill in for history items
        # even with no TMDB account.
        elif (ckind == "vod"
              or (self.mode in ("watchlist", "history", "watched")
                  and snap_kind == "vod")):
            sid = it.get("stream_id")
            if sid is None and self.mode == "history":
                sid = it.get("_key")
            if sid is not None:
                self._request_media_info("vod", sid, self._current_key)
            if ckind == "vod":
                self._detail_film_continue(it)
            if sid is not None:
                self._dl_detail_show({**it, "stream_id": sid}, "movie")
        elif (ckind == "series"
              or (self.mode in ("watchlist", "history", "watched")
                  and snap_kind == "series")):
            sid = it.get("series_id")
            if sid is None and self.mode == "history":
                sid = it.get("_key")
            if sid is not None:
                self._request_media_info("series", sid, self._current_key)

    # -- a film under way: Continue -------------------------------------------------

    def _detail_film_continue(self, it) -> None:
        """A film of the Movies list under way: Continue, how far it got and
        the time left, under its poster and plot; nothing else shows it."""
        box = getattr(self, "d_continue", None)
        if box is None:
            return
        state = None
        if isinstance(it, dict) and it.get("stream_id") is not None:
            pos, dur = self._film_progress(it)
            state = fv.primary(pos, dur, fv.minutes_of(it, dur_secs=dur))
        if state is None or not state.resume:
            self._detail_film = None
            box.hide()
            return
        self._detail_film = it
        left = state.progress.minutes_left
        self.d_continue_btn.setText("  " + tr("card_continue"))
        self.d_continue_btn.setIcon(self.play_mpv.icon())
        self.d_continue_left.setText(tr("home_min_left", n=left) if left else "")
        self.d_continue_left.setVisible(bool(left))
        self.d_continue_bar.setValue(round(max(0.0, min(1.0, state.progress.fraction)) * 1000))
        box.show()

    def _detail_film_refresh(self) -> None:
        """The film shown again: a resume point kept or a film played to its end."""
        it = getattr(self, "_detail_film", None)
        if it is None and self._content_kind() == "vod":
            idx = self.listw.currentIndex()
            it = self.list_model.item_at(idx.row()) if idx.isValid() else None
        if it is not None:
            try:
                self._detail_film_continue(it)
            except Exception:
                log.exception("detail: Continue not drawn again")

    def _detail_film_go_on(self) -> None:
        """Continue: on from where it stopped, without the question."""
        it = getattr(self, "_detail_film", None)
        if not isinstance(it, dict):
            return
        pos, _dur = self._film_progress(it)
        self._film_play(it, pos if pos > 0 else None)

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
        self._show_detail({**ep, "_kind": "episode", "_series_ctx": series})
        self._detail_episode = (ep, dict(series), None, key)
        self._apply_play_icon()

    def _show_continue_episode_detail(self, it) -> None:
        """Continue-watching episode row: show the series' poster + info (plot,
        cast, genre) with the episode's name, since the row itself carries no
        series_id to resolve. ``_info_later``: the series' page asks its
        series_info itself, so nothing is asked twice."""
        ctx = it.get("_series_ctx") or {}
        self.d_logo.show()
        self.play_mpv.show()
        self._detail_name = it.get("name") or it.get("title") or ""
        self.d_logo.setFixedSize(*self.POSTER_SIZE_MEDIA)
        self._position_play_over_poster()
        self.media_info.setMinimumHeight(self.POSTER_SIZE_MEDIA[1])
        self.d_logo.setPixmap(QPixmap())
        self.d_logo.setStyleSheet(self.PLACEHOLDER_LOGO_STYLE)
        self.d_logo.setText(
            (ctx.get("name") or self._detail_name).strip()[:1].upper())
        self._load_detail_poster(ctx, True, "series")
        sid = ctx.get("series_id")
        if sid is not None and not it.get("_info_later"):
            self._request_media_info("series", sid, self._current_key)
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
        return it.get("name") or it.get("title") or ""

    def _load_detail_poster(self, it, is_media: bool,
                            kind: str | None = None) -> None:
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
        title = self._media_title_for_tmdb(it)
        if not title:
            if fallback_url:
                self.poster_art.get(fallback_url, logo)
            return
        kind = kind or ("vod" if self.mode == "vod" else "series")

        def apply(details: dict) -> None:
            if key != self._current_key:
                return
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
        self._tmdb_details = details
        rating = details.get("rating")
        imdb_id = details.get("imdb_id")
        cast = details.get("cast") or []
        stars = f"★ {rating:.1f}/10" if rating else ""
        if imdb_id:
            label = stars or tr("detail_view_imdb")
            self.media_rating_lbl.setText(
                f'<a href="https://www.imdb.com/title/{html.escape(str(imdb_id))}/" '
                f'style="color:{ACCENT}; text-decoration:none;">'
                f'{label}</a>')
            self.media_rating_lbl.show()
        elif stars:
            self.media_rating_lbl.setText(stars)
            self.media_rating_lbl.show()
        else:
            self.media_rating_lbl.hide()
        self._clear_cast_row()
        if cast:
            for member in cast:
                self.cast_lay.insertWidget(
                    self.cast_lay.count() - 1,
                    self._build_cast_chip(member.get("name") or "",
                                          member.get("profile_url"),
                                          member.get("person_id")))
            self.cast_scroll.show()
        else:
            self.cast_scroll.hide()
        if (details.get("overview") or details.get("genres")) \
                and not self.media_info.isVisible():
            self._show_media_info({}, self._current_key)

    CAST_PHOTO_SIZE = 56

    def _clear_cast_row(self) -> None:
        while self.cast_lay.count() > 1:
            w = self.cast_lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.cast_scroll.hide()

    def _build_cast_chip(self, name: str, profile_url: str | None,
                         person_id=None) -> QWidget:
        size = self.CAST_PHOTO_SIZE
        chip = _ClickableWidget()
        if self.tmdb and name:
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(plain_text(tr("detail_cast_find", name=name)))
            # Tab and Enter reach it too; its name is the one under the photo.
            chip.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            chip.setAccessibleName(name)
            chip.setAccessibleDescription(tr("detail_cast_find", name=name))
            chip.clicked.connect(
                lambda: self._on_cast_clicked(name, person_id))
        v = QVBoxLayout(chip)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        photo = QLabel()
        photo.setFixedSize(size, size)
        photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        photo.setStyleSheet(
            f"background:{P['sel']}; border-radius:{size // 2}px; "
            "font-size:18px; font-weight:700;")
        photo.setText(name.strip()[:1].upper() if name else "?")
        v.addWidget(photo, 0, Qt.AlignmentFlag.AlignHCenter)
        name_lbl = QLabel(name)
        name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        name_lbl.setStyleSheet(f"color:{P['muted']}; font-size:10px;")
        name_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        name_lbl.setFixedWidth(size + 16)
        name_lbl.setWordWrap(True)
        v.addWidget(name_lbl)
        if profile_url:
            def apply_photo(pm, photo=photo) -> None:
                photo.setPixmap(self._circular_pixmap(pm, size))
                photo.setText("")
                photo.setStyleSheet("background:transparent;")
            self.poster_art.get(profile_url, apply_photo)
        return chip

    @staticmethod
    def _circular_pixmap(pm: QPixmap, size: int) -> QPixmap:
        scaled = pm.scaled(
            size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation)
        x = max(0, (scaled.width() - size) // 2)
        y = max(0, (scaled.height() - size) // 2)
        cropped = scaled.copy(x, y, size, size)
        out = QPixmap(size, size)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addEllipse(0, 0, size, size)
        p.setClipPath(path)
        p.drawPixmap(0, 0, cropped)
        p.end()
        return out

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
                vod = client.vod_streams(None) or []
            series = held("held_series")
            if series is None:
                series = client.series_list(None) or []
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

    def _ensure_cast_dialog(self) -> QDialog:
        """Create (once) a reusable, non-modal, always-on-top panel that
        lists a cast member's other titles. Non-modal so the cast strip on
        the right stays clickable - clicking another cast member just
        refreshes this same panel instead of stacking new dialogs."""
        d = getattr(self, "_cast_dialog", None)
        if d is not None:
            return d
        d = QDialog(self)
        # Tool + stay-on-top keeps it above the main window without blocking
        # it, so you can pick another cast member while it is open.
        d.setWindowFlags(Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint)
        d.setModal(False)
        d.setMinimumSize(440, 520)
        lay = QVBoxLayout(d)
        self._cast_status = QLabel("")
        self._cast_status.setStyleSheet(f"color:{P['muted2']}; font-size:11px;")
        self._cast_status.setWordWrap(True)
        lay.addWidget(self._cast_status)
        self._cast_result_list = QListWidget()
        # Room for a poster thumbnail beside each title.
        self._cast_result_list.setIconSize(QSize(46, 69))
        self._cast_result_list.setStyleSheet(
            "QListWidget::item { padding: 4px; }")
        self._cast_result_list.itemDoubleClicked.connect(
            lambda item: self._play_cast_match(item, d))
        lay.addWidget(self._cast_result_list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(d.hide)
        buttons.accepted.connect(d.hide)
        for b in buttons.buttons():
            b.setIcon(QIcon())
        lay.addWidget(buttons)
        self._cast_dialog = d
        return d

    def _on_cast_clicked(self, name: str, person_id) -> None:
        if not self.tmdb:
            return
        d = self._ensure_cast_dialog()
        d.setWindowTitle(tr("actor_other_titles", name=name))
        self._cast_result_list.setAccessibleName(d.windowTitle())
        status = self._cast_status
        result_list = self._cast_result_list
        result_list.clear()
        status.setText(tr("actor_lookup_filmography"))
        # Each click starts a new lookup; stamp a token so stale async
        # callbacks from a previously clicked cast member are ignored.
        token = getattr(self, "_cast_token", 0) + 1
        self._cast_token = token

        def show_matches(titles: list[str]) -> None:
            if self._cast_token != token:
                return
            status.setText(tr("actor_searching_playlist"))

            def with_matches(matches) -> None:
                if self._cast_token != token:
                    return
                result_list.clear()
                if not matches:
                    status.setText(tr("actor_no_matches"))
                    return
                status.setText(tr("actor_matches_found", n=len(matches)))
                for it, kind in matches:
                    label = (f"{it.get('name') or it.get('title')}"
                            f"  ({tr('misc_movie') if kind == 'vod' else tr('misc_series')})")
                    item = QListWidgetItem(label)
                    item.setData(Qt.ItemDataRole.UserRole, (it, kind))
                    result_list.addItem(item)
                    self._load_cast_match_poster(it, kind, item)

            self._find_playlist_matches(titles, with_matches)

        def with_person_id(pid) -> None:
            if self._cast_token != token:
                return
            if not pid:
                status.setText(tr("actor_not_found_tmdb", name=name))
                return
            credits = self.tmdb.get_person_credits(pid, show_matches)
            if credits is not None:
                show_matches(credits)

        if person_id:
            with_person_id(person_id)
        else:
            # Cast names that came from the provider's plain-text list have
            # no TMDB id yet - resolve it by name first, then fetch credits.
            status.setText(tr("actor_lookup_member"))
            pid = self.tmdb.resolve_person_id(name, with_person_id)
            if pid is not None:
                with_person_id(pid)
        d.show()
        d.raise_()
        d.activateWindow()

    def _load_cast_match_poster(self, it, kind, item) -> None:
        """Fetch a poster thumbnail for a cast-filmography match and set it as
        the list item's icon.

        Resolved through the same cover service the middle list uses, and
        through the same image cache, so a title shows here exactly the
        artwork it shows there - and instantly when the list has already
        fetched it. This panel used to reach straight for the provider's raw
        icon URL instead. For titles whose provider artwork is a dead proxy
        the list still finds a poster (it rewrites an embedded TMDB path out
        of that URL, or uses the title-search poster) while this panel got
        nothing: "some of them show, not all"."""
        def apply(pm) -> bool:
            """Set the thumbnail. Returns False when there was no usable
            artwork, so the caller can fall back to the next source."""
            if pm is None or pm.isNull():
                return False
            try:
                icon_pm = pm.scaled(
                    46, 69, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
                item.setIcon(QIcon(icon_pm))
            except RuntimeError:
                pass  # the list item was cleared before the art arrived
            return True

        def from_tmdb() -> None:
            if not self.tmdb:
                return
            title = it.get("name") or it.get("title") or ""
            tmdb_kind = "vod" if kind == "vod" else "series"

            def got(d) -> None:
                poster = (d or {}).get("poster_url")
                if poster:
                    self.logos.get(poster, apply)

            details = self.tmdb.get_full(title, tmdb_kind, got)
            if details is not None:
                got(details)

        cover = getattr(self, "cover", None)
        url = (cover.cover_url(it, kind) if cover is not None
               else (it.get("stream_icon") or it.get("cover")))
        if url:
            # ...and if even that comes back empty (a dead host, a 404),
            # fall through to a TMDB title search rather than stopping at the
            # failed URL and leaving the row blank for good.
            self.logos.get(url, lambda pm: apply(pm) or from_tmdb())
            return
        from_tmdb()

    def _play_cast_match(self, item, dialog) -> None:
        """Open a title picked from a cast member's filmography exactly as if
        it had been picked from its own section: it starts playing at once,
        and the middle column lands on it in its category with the detail
        panel filled in."""
        it, kind = item.data(Qt.ItemDataRole.UserRole)
        dialog.hide()
        if kind == "vod":
            # Start the stream FIRST. Landing the list on this title reloads
            # its category from the provider, and doing that first left the
            # stream waiting behind that fetch - "ten seconds instead of one"
            # compared with picking the same film straight from a category,
            # where the list is already loaded and nothing else is in flight.
            #
            # The URL is built here rather than through play_item, whose
            # routing keys off whichever section the classic view happens to
            # be in - the cast panel can be opened from any of them, and a
            # movie must never be built as a live URL (same reason Home builds
            # its own).
            sid = it.get("stream_id")
            url = (self.client.vod_url(sid, it.get("container_extension"))
                   if sid is not None else it.get("_url"))
            if not url:
                return
            title = it.get("name") or it.get("title") or "dopeIPTV"
            log.info("cast pick: play %r -> %s", for_log(title), redact_url(url))
            self._start_playback(
                url, title, it.get("stream_icon") or it.get("cover"),
                self._item_key(it), "movie", item=it)
            # Now catch the list up. The detail panel is filled straight away
            # so the right-hand side shows THIS film even before the category
            # finishes loading.
            try:
                self._current_key = self._item_key(it)
                self._show_detail(it)
            except Exception:
                pass
            self._reveal_item_in_list(it, "vod")
            return
        if kind == "series":
            # A show: its own page rather than "play" it (mw_series_page).
            self._open_series_page(it)
            return
        # A movie: select it where it lives, then play it. _reveal_item_in_list
        # is the same path Home uses - it rides the category load instead of
        # guessing at a fixed delay, which is why the old hand-rolled version
        # usually landed before the list existed and just played the film with
        # nothing selected and an empty detail panel.
        self._reveal_item_in_list(it, "vod")
        self.play_item(it, "mpv")

    def _clear_epg_rows(self) -> None:
        while self.epg_lay.count() > 1:
            w = self.epg_lay.takeAt(0).widget()
            if w:
                # Hide *now*, not just deleteLater: a taken-out widget stays a
                # visible child at its old geometry until the deferred delete
                # runs, and rebuilding the rows inside a context menu's nested
                # event loop painted old and new rows on top of each other
                # (double-exposed programme list).
                w.hide()
                w.deleteLater()

    def _epg_note(self, text: str) -> None:
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color:{P['muted2']}; font-size:12px;")
        lbl.setWordWrap(True)
        self.epg_lay.insertWidget(self.epg_lay.count() - 1, lbl)

    def _request_epg(self, it=None) -> None:
        # An explicit *it* (a live channel tuned from Home) bypasses the
        # list-selection and mode checks: the caller knows it's live, and the
        # classic list may still be showing another mode/row at this point.
        explicit = it is not None
        if it is None:
            it = self.list_model.item_at(self.listw.currentIndex().row())
        if not it or (self.series_ctx and not explicit):
            return
        # Live channels in the live/fav views, and live rows opened from History.
        is_live = (explicit
                   or self._content_kind() in ("live", "fav")
                   or (self.mode == "history" and it.get("_kind") == "live"))
        if not is_live:
            return
        sid = it.get("stream_id")   # may be None for a History row
        key = self._item_key(it)
        self._clear_epg_rows()
        self._epg_note(tr("status_loading_programme_guide"))
        # The window owns the guide's load (and its loading strip): a guide
        # not in yet is loaded under its token - also when the lookup below
        # gets to the download first - and this panel is asked again then.
        ensure = getattr(self, "_ensure_xmltv_loaded", None)
        if ensure is not None:
            ensure()

        def fetch():
            # Many providers' short_epg returns only 2-3 entries even when the
            # downloaded XMLTV guide has the full schedule. Gather every source
            # and keep whichever has the most, so the panel isn't capped at a
            # couple of "next" entries. The provider sources need a stream_id
            # (absent on History rows); the XMLTV guide matches by name.
            candidates = []
            sources = [lambda: self.xmltv.listings_for(it, limit=24)]
            if sid is not None:
                sources = [lambda: self.client.short_epg(sid, 24),
                           lambda: self.client.epg_table(sid)] + sources
            for src in sources:
                try:
                    got = src()
                except Exception:
                    got = None
                if got:
                    candidates.append(got)
            return max(candidates, key=len) if candidates else []

        run_async(self.pool, fetch,
                  lambda e: self._show_epg(e, key),
                  lambda _: self._epg_error(key))

    def _epg_error(self, key) -> None:
        if key != self._current_key:
            return
        self.now_card.hide()
        self._clear_epg_rows()
        self._epg_note(tr("detail_epg_failed"))

    # -- movie/series info ---------------------------------------------------------

    def _request_media_info(self, kind: str, mid, key) -> None:
        cached = self._info_cache.get((kind, mid))
        if cached is not None:
            self._show_media_info(cached, key)
            return
        self._epg_note(tr("detail_info_loading"))
        if kind == "vod":
            fetch = lambda: (
                self.client.vod_info(mid) or {}).get("info") or {}
        else:
            fetch = lambda: (
                self.client.series_info(mid) or {}).get("info") or {}

        def done(info):
            if not isinstance(info, dict):
                info = {}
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
        if key != self._current_key:
            return
        self._clear_epg_rows()
        td = self._tmdb_details or {}
        plot = tagless.plain(str(
            info.get("plot") or info.get("description")
            or td.get("overview") or "")).strip()
        # Explicitly plain: the music panel switches this label to rich
        # text, and a QLabel left in that mode renders provider/TMDB prose
        # as markup - including <img src="http://...">, which would fetch a
        # remote image straight from a synopsis.
        self.media_plot.setTextFormat(Qt.TextFormat.PlainText)
        self.media_plot.setText(plot)
        self.media_plot.setVisible(bool(plot))

        parts: list[str] = []
        simple = (
            (tr("detail_genre"), info.get("genre") or td.get("genres")),
            (tr("detail_director"), info.get("director")),
            (tr("detail_released"),
             info.get("releasedate") or info.get("releaseDate")
             or td.get("release_date")),
            (tr("detail_duration"), info.get("duration")),
            (tr("detail_rating"), info.get("rating")),
        )
        for label, value in simple:
            value = str(value or "").strip()
            if value:
                parts.append(f"<b>{html.escape(label)}:</b> "
                             f"{html.escape(value)}")
        cast = str(info.get("cast") or info.get("actors") or "").strip()
        if cast:
            names = [n.strip() for n in cast.split(",") if n.strip()]
            if self.tmdb:
                rendered = [
                    f'<a href="cast:{html.escape(n)}" '
                    f'style="color:{ACCENT}; text-decoration:none;">'
                    f'{html.escape(n)}</a>' for n in names]
            else:
                rendered = [html.escape(n) for n in names]
            parts.append(f"<b>{html.escape(tr('detail_cast'))}:</b> "
                         + ", ".join(rendered))
        elif self.tmdb and td.get("cast"):
            names = [c.get("name") for c in td["cast"]
                     if c.get("name")]
            rendered = [
                f'<a href="cast:{html.escape(n)}" '
                f'style="color:{ACCENT}; text-decoration:none;">'
                f'{html.escape(n)}</a>' for n in names]
            if rendered:
                parts.append(f"<b>{html.escape(tr('detail_cast'))}:</b> "
                             + ", ".join(rendered))
        self.media_meta.setText("<br>".join(parts))
        self.media_meta.setVisible(bool(parts))

        self.media_info.setVisible(bool(plot or parts))
        if not (plot or parts):
            self._epg_note(tr("detail_no_info"))

    def _on_cast_link(self, href: str) -> None:
        if href.startswith("cast:"):
            self._on_cast_clicked(href[len("cast:"):], None)

    # Default number of upcoming programmes shown in the right column, and the
    # range the setting allows.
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
        self.now_card.hide()
        self._clear_epg_rows()
        self._current_epg = None
        now = datetime.now().astimezone()
        all_posts, upcoming = [], []
        current = None
        seen: set = set()
        shift = None if delay_minutes is None else timedelta(minutes=delay_minutes)
        for e in listings or []:
            start, stop = epg_times(e)
            if shift is None:
                start, stop = self._apply_epg_delay(start), self._apply_epg_delay(stop)
            elif shift:
                start = start + shift if start is not None else None
                stop = stop + shift if stop is not None else None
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
            post = {"title": title, "desc": desc,
                    "start": start, "stop": stop}
            all_posts.append(post)
            if start and stop and start <= now < stop and not current:
                current = post
            elif start and now < start:
                upcoming.append(post)   # any future programme; sliced below
        upcoming.sort(key=lambda p: p["start"])

        if current:
            self._current_epg = current
            self.now_time.setText(
                f"● {tr('detail_now')}   "
                f"{current['start']:%H:%M} – {current['stop']:%H:%M}")
            self.now_title.setText(
                current["title"] or tr("detail_unknown_programme"))
            self.now_desc.setText(current["desc"][:400])
            self._refresh_progress()
            if not self._player_fs:
                self.now_card.show()
            if self.player:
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

        for post in upcoming[:self._epg_upcoming_count()]:
            self._epg_card(post)

        if not current and not upcoming:
            dated = sorted(
                (p for p in all_posts if p["start"]),
                key=lambda p: p["start"])
            if dated:
                self._epg_note(tr("detail_epg_times_wrong"))
                for post in dated[-6:]:
                    self._epg_card(post, with_date=True)
            else:
                self._epg_note(tr("epg_no_guide_available"))

    def _epg_card(self, post, with_date: bool = False) -> None:
        card = QFrame(objectName="EpgRow")
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(12)
        when = post["start"]
        # Not "%-d/%-m": that is glibc-only, and on Windows strftime raised
        # ValueError and this list was never shown.
        stamp = (f"{when.day}/{when.month} {when:%H:%M}" if with_date
                 else f"{when:%H:%M}")
        t = QLabel(stamp, objectName="EpgRowTime")
        t.setFixedWidth(84 if with_date else 44)
        t.setAlignment(Qt.AlignmentFlag.AlignTop)
        ti = QLabel(post["title"] or tr("detail_unknown_programme"),
                    objectName="EpgRowTitle")
        ti.setTextFormat(Qt.TextFormat.PlainText)       # the guide's words
        ti.setWordWrap(True)
        row.addWidget(t, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(ti, 1)
        card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        card.customContextMenuRequested.connect(
            lambda pos, c=card, po=post:
            self._epg_programme_menu(po, c.mapToGlobal(pos)))
        # Its menu from the keyboard as well (Tab to it, the menu key or
        # Shift+F10), read as the time and the title it shows.
        card.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        card.setAccessibleName(f"{stamp} {ti.text()}")
        self.epg_lay.insertWidget(self.epg_lay.count() - 1, card)

    # -- record / remind straight from a guide entry -------------------------

    def _epg_programme_menu(self, post, global_pos) -> None:
        """Right-click a programme (in the detail pane's guide) to record it or
        set a reminder - the same actions the middle list and grid offer."""
        it = self.list_model.item_at(self.listw.currentIndex().row())
        if not it or it.get("stream_id") is None:
            return
        start = post["start"].timestamp() if post.get("start") else 0.0
        stop = post["stop"].timestamp() if post.get("stop") else 0.0
        now = datetime.now().astimezone().timestamp()
        m = QMenu(self)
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

    def _record_programme(self, ch, post, start_ts, stop_ts) -> None:
        if not self._within_storage_cap():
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
            minutes = max(1, int((stop_ts + after * 60 - now) // 60) + 1)
            self._record_now(ch, minutes, title_override=title)
            return
        if ch.get("stream_id") is None:
            return
        if not self._rec_private_ok():
            return
        # A portal's link would be long dead by then: such a recording asks
        # for its address when it starts.
        url, extra = self._scheduled_address(ch)
        if not url and RecordingManager.LATER not in extra:
            return
        start, stop = series_rules.padded(start_ts, stop_ts, before, after, now)
        # The programme's own times and channel go with the job, so a
        # series rule knows this airing is recorded already.
        extra.update({"stream_key": series_rules.stream_key(ch),
                      "prog_start": start_ts, "prog_stop": stop_ts})
        self.rec.add_job(url, title, start, stop,
                         icon=ch.get("stream_icon"),
                         channel=self.channel_display_name(ch),
                         extra=extra)

    def _refresh_progress(self) -> None:
        e = self._current_epg
        if not e:
            return
        now = datetime.now().astimezone()
        if now >= e["stop"]:
            self._current_epg = None
            self._request_epg()
            return
        total = (e["stop"] - e["start"]).total_seconds()
        if total > 0:
            pct = (now - e["start"]).total_seconds() / total * 100
            self.now_bar.setValue(max(0, min(100, int(pct))))
