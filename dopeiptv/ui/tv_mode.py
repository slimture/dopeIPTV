"""TV mode's screens: a full-screen layout of its own, run from a remote.

Along the top the tabs - Home, Channels, Guide, Movies, Series, Library,
Search, Options - and under them the screen: Home's shelves (continue
watching, favorites, live now), categories and then their channels with
what is on, the guide (the app's own, larger), the films and series in
posters, this computer's and the home server's own library
(ui/tv_library.py), a search with a keyboard on screen, and the few
options that matter on a
TV - recording what plays among them. While a stream goes on behind the
page, what plays is in a row of its own above the tabs (Up from a tab; OK
there is the picture). Inside safe
margins (a TV's overscan cuts the edges off), in the theme's colours with
the accent as the focus ring.

Everything is reached with the arrows (core/tv_nav.py: a list moves its
own rows, else the nearest element that way; up from a screen's top is
its tab), OK plays or opens, Back goes back a step and then to Home, and
on Home asks to leave TV mode (pressed again, it leaves). The page is laid
out for the full screen before it is first drawn (``prepare``). The
data is the window's (its stores, its client, its guide) and playing goes
through the window's own path (ui/mw_tv.py); nothing here plays itself.
Here: the page, the screens' base, Home, Channels and Options; the guide,
Movies/Series and Search are in ui/tv_screens.py.
"""

from __future__ import annotations

import os
import time

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QMargins, QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QScrollArea, QStackedWidget,
    QVBoxLayout, QWidget,
)

from ..core import genres, tv_nav, view_size
from ..core.fav_look import Look
from ..core.log import log
from ..core.profiles import adult_category, adult_item
from ..core.workers import run_async
from ..i18n import tr
from . import a11y
from .genre_colours import facts_words
from .mw_fav_folders import FAV_CAT_PREFIX as FAV_PREFIX
from .theme import P
from .tv_widgets import (
    ColourLegend, TvGrid, TvList, TvShelf, TvTile, font,
    px, reveal, set_unit,
)
from .widgets import WhileShown, plain_text


def programme_line(entry: dict) -> str:
    """TV mode's programme label, with episode details for a named episode."""
    title = entry.get("title") or ""
    if not entry.get("subtitle"):
        return title
    return " · ".join(filter(None, (title, facts_words(entry))))


def now_next(window, it: dict) -> tuple[str, str, float | None]:
    """What is on a channel (its time and title), what comes next, and how
    far the one on air has got - from the guide, "" where it knows none.
    Only a guide in memory: one not in yet is never loaded here, on the
    window's thread (a download and parse froze TV mode, and its loading
    strip had no end) - the window loads it on the pool and the screens
    show it once it is in (``TvPage.guide_in``)."""
    try:
        guide = window.xmltv
        if not guide.is_loaded():
            ensure = getattr(window, "_ensure_xmltv_loaded", None)
            if callable(ensure):
                ensure()
            return "", "", None
        progs = guide.listings_for(it, 2) or []
    except Exception:
        progs = []
    if not progs:
        return "", "", None
    now = time.time()
    # A match may also be on Home's live and favourite channel tiles.
    # Hide the same details there, including a result in the next title.
    from ..core import sport
    from . import tv_sport
    protected = [(kind := genres.genre_of_entry(p)) == genres.SPORT
                 or (kind in (None, genres.OTHER) and sport.fixture(p.get("title"), p.get("subtitle", "")))
                 for p in progs[:2]]
    hide = any(protected) and tv_sport.preferences(window).spoilers
    first = progs[0]
    start, stop = float(first.get("start_timestamp") or 0), float(first.get("stop_timestamp") or 0)
    title = tr("sport_hidden") if hide and protected[0] else programme_line(first)
    on = (f"{time.strftime('%H:%M', time.localtime(start))}–"
          f"{time.strftime('%H:%M', time.localtime(stop))}  {title}")
    frac = ((now - start) / (stop - start)
            if stop > start and start <= now and not (hide and protected[0]) else None)
    nxt = ""
    if len(progs) > 1:
        nxt = tr("tv_next", time=time.strftime(
            "%H:%M", time.localtime(float(progs[1].get("start_timestamp") or 0))),
            title=tr("sport_hidden") if hide and protected[1] else programme_line(progs[1]))
    return on, nxt, frac


def _sig(channels: list) -> tuple:
    return tuple((c.get("stream_id"), c.get("name")) for c in channels)


def _kids(window) -> bool:
    """A kids profile in use: no category named for adults and nothing the
    provider marks for them, as in the window's own lists (mw_profiles)."""
    return bool(getattr(window, "_profile_kids", lambda: False)())


def _cat_ok(window, mode: str, cid, name: str, own) -> bool:
    """For a kids profile: whether a category may be listed - none named
    for adults, and with "Only what a grown-up allows" only what one chose
    (mw_profiles._kids_cat_ok, the window's own rule)."""
    ok = getattr(window, "_kids_cat_ok", None)
    return bool(ok(mode, cid, name, own)) if callable(ok) else not adult_category(name, own)


#: The theme's accents a drawn logo of the home server's shelf takes, one
#: by the channel's name (ui/theme.py's ACCENTS).
DRAWN_ACCENTS = ("blue", "purple", "teal", "green", "orange", "pink", "indigo", "mint")


def _set_image(tile: TvTile, url, loader, *, cached_only: bool = False) -> None:
    """*tile*'s picture from *loader*, now or when it comes."""
    if not url or loader is None:
        return
    pm = loader.cache.get(url)
    if pm is not None:
        tile.set_pixmap(pm)
        return
    if cached_only:
        return

    def got(pm, tile=tile) -> None:
        if not sip.isdeleted(tile) and pm is not None and not pm.isNull():
            tile.set_pixmap(pm)
    loader.get(url, got)


# -- screens ---------------------------------------------------------------------------

class TvScreen(QWidget):
    """One screen under the tabs. The page asks it what can take the focus,
    whether an arrow moves inside it (a list's rows), what OK and Back do
    there; everything else is the page's."""

    key = ""

    def __init__(self, page: "TvPage") -> None:
        super().__init__()
        self.page = page
        self.w = page.window

    def enter(self) -> None:
        """Shown: fill or refresh what it shows."""

    def read_source(self, work, done, failed) -> None:
        """A reply for a source left meanwhile must not refill this screen."""
        client = self.w.client
        profile = getattr(self.w, "_profile_gen", 0)

        def current():
            return (not sip.isdeleted(self) and self.w.client is client
                    and getattr(self.w, "_profile_gen", 0) == profile)

        run_async(self.w.pool, work, lambda got: done(got) if current() else None,
                  lambda err: failed(err) if current() else None)

    def focusables(self) -> list[QWidget]:
        return []

    def first_focus(self) -> QWidget | None:
        got = self.focusables()
        return got[0] if got else None

    def move(self, cur: QWidget, direction: str) -> bool:
        """An arrow inside the screen; False hands it to the page."""
        if isinstance(cur, (TvList, TvGrid)) and direction in ("up", "down"):
            return cur.step(direction)
        if isinstance(cur, TvGrid):
            return cur.step(direction)
        return False

    def activate(self, cur: QWidget) -> None:
        """OK on something that is not a tile (a list's row)."""

    def back(self, cur: QWidget | None) -> bool:
        """Back inside the screen; False leaves it."""
        return False

    def page_step(self, cur: QWidget | None, direction: str) -> bool:
        """Channel up/down: a page of a list."""
        if isinstance(cur, (TvList, TvGrid)):
            by = cur.page_rows() if isinstance(cur, TvList) else max(1, cur.columns() * 2)
            return cur.step(direction, by)
        return False

    def focused_item(self, cur: QWidget | None) -> dict | None:
        """The channel the focus is on (for the red key), or None."""
        if isinstance(cur, TvTile) and isinstance(cur.payload, tuple) \
                and cur.payload[0] == "channel":
            it = cur.payload[1]
            return it if isinstance(it, dict) else None
        if isinstance(cur, TvList) and cur.model_.kind == "live":
            return cur.current_item()
        return None

    def download_target(self, cur: QWidget | None) -> tuple | None:
        """The title the focus is on whose downloads the red key opens
        (the window's _tv_dl_menu says what each is), or None."""
        if isinstance(cur, TvTile) and isinstance(cur.payload, tuple) \
                and cur.payload[0] in ("movie", "series", "continue") \
                and isinstance(cur.payload[1], dict):
            return cur.payload[:2]
        return None

    def _title(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setTextFormat(Qt.TextFormat.PlainText)      # a category's, a series' name
        lbl.setFont(font(34, bold=True))
        lbl.setStyleSheet(f"color:{P['text']};")
        return lbl

    def _note(self, text: str = "") -> QLabel:
        lbl = QLabel(text)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setFont(font(28))
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"color:{P['muted']};")
        return lbl


class HomeScreen(TvScreen):
    """What the paired home server plays, continue watching, favorite
    channels and what is on now."""

    key = "home"
    LIVE_MAX = 18
    #: The most events the Sport shelf shows.
    SPORT_MAX = 18
    #: How often the home server is asked what it plays while Home shows.
    SERVER_EVERY_MS = 5000

    def __init__(self, page: "TvPage") -> None:
        super().__init__(page)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.area.setStyleSheet("background: transparent;")
        lay.addWidget(self.area)
        self.shelves: list[TvShelf] = []
        self.empty_tile: TvTile | None = None
        self._live: TvShelf | None = None
        self._lineup: list | None = None
        self._body: QVBoxLayout | None = None
        self._sport: TvShelf | None = None
        self._virtual: TvShelf | None = None
        self._sport_gen = 0
        self._sport_current = lambda: False
        # What the paired home server plays (ui/mw_home_tv.py): a shelf of
        # its own at the top, asked again while Home shows.
        self._server: TvShelf | None = None
        self._server_keys: tuple = ()
        self._server_gen = 0
        self._server_timer = QTimer(self)
        self._server_timer.setInterval(self.SERVER_EVERY_MS)
        self._server_timer.timeout.connect(self._fetch_server)
        self._server_timer.timeout.connect(self._virtual_refresh)

    def enter(self) -> None:
        self.rebuild()

    def showEvent(self, e) -> None:                     # noqa: N802 - Qt hook
        super().showEvent(e)
        self._server_timer.start()

    def hideEvent(self, e) -> None:                     # noqa: N802 - Qt hook
        super().hideEvent(e)
        self._server_timer.stop()

    def rebuild(self) -> None:
        old = self.area.takeWidget()
        if old is not None:
            old.deleteLater()
        canvas = QWidget()
        canvas.setStyleSheet("background: transparent;")
        body = QVBoxLayout(canvas)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(px(30))
        self._body = body
        self.shelves, self.empty_tile, self._live = [], None, None
        w = self.w
        self._server = TvShelf("")
        self._server.hide()
        self._server_keys = ()
        self._add(self._server)
        self._fetch_server()
        try:
            rows = list(w._continue_rows())[:14]
        except Exception:
            rows = []
        if rows:
            shelf = TvShelf(tr("home_resume"))
            for it in rows:
                left = _minutes_left(it)
                tile = TvTile(str(it.get("name") or it.get("title") or "?"),
                              tr("home_min_left", n=left) if left else "",
                              w=400, h=225, kind="wide",
                              progress=float(it.get("_progress_pct") or 0) / 100.0)
                tile.payload = ("continue", it)
                tile.clicked.connect(self._clicked)
                kind = "episode" if it.get("_kind") == "episode" else "vod"
                _set_image(tile, _art(w, it, kind), w.poster_art)
                shelf.add(tile)
            self._add(shelf)
        try:
            favs = list(w._favorite_channels())[:24]
        except Exception:
            favs = []
        if favs:
            shelf = TvShelf(tr("nav_favorites"))
            for it in favs:
                shelf.add(self._channel_tile(it, favs))
            self._add(shelf)
        live = self._live_channels()
        shelf = TvShelf(tr("tv_live_now"))
        for it in live:
            shelf.add(self._channel_tile(it, live))
        self._live = shelf
        self._add(shelf)
        if not live:
            shelf.hide()
        if len(live) < self.LIVE_MAX:
            self._fetch_lineup()
        local = self._virtual_rows()
        self._virtual = TvShelf(tr("virtual_channels"))
        self._add(self._virtual)
        self._virtual_refresh(local)
        # What sport is on now and later on the channels the lists show
        # (core/sport.py), filled in once read on the pool.
        self._sport = TvShelf(tr("genre_sport"))
        self._sport.hide()
        self._add(self._sport)
        self._fetch_sport()
        if not rows and not favs and not live and not local:
            self.empty_tile = TvTile(tr("fav_channels"), w=420, h=90, kind="option")
            self.empty_tile.payload = ("screen", "channels")
            self.empty_tile.clicked.connect(self._clicked)
            self._empty_note = self._note(tr("tv_home_empty"))
            body.addWidget(self._empty_note)
            body.addWidget(self.empty_tile)
        body.addStretch(1)
        self.area.setWidget(canvas)

    def _add(self, shelf: TvShelf) -> None:
        if self._body is not None:
            self._body.addWidget(shelf)
        self.shelves.append(shelf)

    def _channel_tile(self, it: dict, lineup: list) -> TvTile:
        on, _next, frac = now_next(self.w, it)
        tile = TvTile(str(it.get("name") or "?"), on, w=300, h=170, kind="logo",
                      progress=frac)
        tile.payload = ("channel", it, lineup)
        tile.clicked.connect(self._clicked)
        _set_image(tile, it.get("stream_icon"), self.w.logos)
        return tile

    def _live_channels(self) -> list[dict]:
        """Channels watched lately, then the line-up's first: those with
        something on air first."""
        w = self.w
        seen: set[str] = set()
        out: list[dict] = []
        for e in list(getattr(w.history, "entries", [])):
            if e.get("_kind") == "live" and e.get("stream_id") is not None:
                sid = str(e.get("stream_id"))
                if sid not in seen:
                    seen.add(sid)
                    out.append(e)
        for it in self._lineup or []:
            sid = str(it.get("stream_id"))
            if sid not in seen:
                seen.add(sid)
                out.append(it)
        kids = _kids(w)
        out = [it for it in w._visible_catalog(out, "live")
               if not (kids and adult_item(it))][:self.LIVE_MAX]
        return sorted(out, key=lambda it: now_next(w, it)[2] is None)

    def _fetch_lineup(self) -> None:
        if self._lineup is not None:
            return
        self._lineup = []
        w, client = self.w, self.w.client
        keep = w._catalog_filter("live")

        def work():
            return [c for c in (client.live_streams(None) or [])[:400]
                    if c.get("stream_id") is not None and keep(c)][:self.LIVE_MAX]

        self.read_source(work, self._lineup_in, lambda _e: None)

    def _lineup_in(self, chans) -> None:
        self._lineup = list(chans or [])
        if not self._lineup or sip.isdeleted(self):
            return
        shelf = self._live
        if self.empty_tile is not None or shelf is None or sip.isdeleted(shelf):
            # Built empty: built again, with what is on now.
            self.rebuild()
            if self.page.current == self.key:
                self.page.focus_into()
            return
        live = self._live_channels()
        have = {str(t.payload[1].get("stream_id")) for t in shelf.tiles()
                if isinstance(t.payload, tuple)}
        for it in live:
            if str(it.get("stream_id")) not in have:
                shelf.add(self._channel_tile(it, live))
        shelf.setVisible(bool(shelf.tiles()))

    def _virtual_rows(self):
        return [*getattr(self.w, "_virtual_rows", lambda: [])(),
                *getattr(self.w, "_virtual_server_rows", lambda: [])()]

    def _virtual_refresh(self, rows=None) -> None:
        shelf = self._virtual
        if shelf is None or sip.isdeleted(shelf):
            return
        if rows is None:
            rows = self._virtual_rows()
        from .mw_virtual_channels import channel_name, programme_guide
        now = time.time()
        shown = [(c, slots[0]) for c in rows if (slots := programme_guide(c, now, 1))]
        tiles = shelf.tiles()
        if [c.uid for c, _ in shown] != [tile.payload[1] for tile in tiles]:
            focused = bool(tiles) and self.page.focus_widget() in tiles
            shelf.clear()
            for channel, _ in shown:
                tile = TvTile(channel_name(channel), w=360, h=170, kind="wide")
                tile.payload = ("virtual", channel.uid)
                tile.clicked.connect(self._clicked)
                shelf.add(tile)
            if focused:
                self.page.focus_into()
            tiles = shelf.tiles()
        shelf.setVisible(bool(tiles))
        # A home with only shared channels starts empty until its first
        # guide arrives. Do not rebuild it (or ask for the lineup again).
        if self.empty_tile is not None:
            move = bool(tiles) and self.page.focus_widget() is self.empty_tile
            self._empty_note.setVisible(not tiles)
            self.empty_tile.setVisible(not tiles)
            if move:
                self.page.focus_into()
        for (channel, slot), tile in zip(shown, tiles, strict=True):
            tile.progress = max(0.0, now - slot.start) / (slot.end - slot.start)
            tile.set_text(channel_name(channel), slot.video.title if hasattr(slot, "video") else slot.title)

    def _fetch_sport(self, *, local_only: bool = False) -> None:
        """The Sport shelf's events, looked for on the pool in the guide in
        memory - over every channel the lists show; nothing is loaded for
        it, and offline there is none."""
        self._sport_gen += 1
        w = self.w
        from ..core import optional_tools
        if not optional_tools.enabled(getattr(w, "settings", None), "sport"):
            return
        try:
            guide = w.xmltv
            if not guide.is_loaded() or getattr(w, "_offline", lambda: False)():
                return
            delay = int(w._epg_delay_minutes()) * 60
        except Exception:
            return
        from ..core import sport
        from . import tv_sport
        gen, client, most = self._sport_gen, w.client, self.SPORT_MAX
        profile = getattr(w, "_profile_gen", 0)
        prefs = tv_sport.preferences(w)
        keep = tv_sport.channel_filter(w)

        def current() -> bool:
            return (w.client is client and getattr(w, "_profile_gen", 0) == profile
                    and not getattr(w, "_profile_locked", lambda: False)()
                    and not getattr(w, "_offline", lambda: False)()
                    and w.xmltv is guide and guide.is_loaded()
                    and int(w._epg_delay_minutes()) * 60 == delay
                    and tv_sport.preferences(w) == prefs)

        self._sport_current = current

        def work():
            channels = client.held_live() if local_only else client.live_streams(None)
            rows = [c for c in (channels or [])
                    if c.get("stream_id") is not None and keep(c)]
            now = time.time()
            start, stop = sport.window(now, delay)
            airings = guide.airings_where(rows, start, stop, genres.SPORT, fallback=sport.fixture)
            return gen, tv_sport.shelf_events(airings, now, delay, prefs, most), local_only

        self.read_source(work, self._sport_in, lambda _e: None)

    def _sport_in(self, got) -> None:
        gen, evs, local_only = got
        shelf = self._sport
        if gen != self._sport_gen or shelf is None or sip.isdeleted(self) \
                or sip.isdeleted(shelf) or shelf.tiles() or not evs or not self._sport_current():
            return
        from . import tv_sport
        prefs = tv_sport.preferences(self.w)
        keep = tv_sport.channel_filter(self.w)
        now = time.time()
        for ev in evs:
            if not all(map(keep, ev.channels)):
                continue
            tile = TvTile(tv_sport.label(ev, prefs), tv_sport.line(ev, now), w=340, h=170,
                          kind="logo", progress=None if prefs.spoilers else ev.progress(now))
            tile.payload = ("sport", ev, gen)
            tile.clicked.connect(self._clicked)
            if not prefs.spoilers:
                _set_image(tile, ev.channel.get("stream_icon"), self.w.logos, cached_only=local_only)
            shelf.add(tile)
        shelf.setVisible(bool(shelf.tiles()))

    def sport_changed(self, *, local_only: bool = True) -> None:
        """Immediately retire exposed titles, art and any outstanding reply."""
        self._sport_gen += 1
        shelf = self._sport
        if shelf is None or sip.isdeleted(shelf):
            return
        focused = self.page.focus_widget() in shelf.tiles()
        shelf.hide()
        shelf.clear()
        # TV Home stays constructed after leaving TV mode. The next entry
        # rebuilds it. A preference edit cannot load a guide, list or logo.
        if not getattr(self.w, "_tv_on", True) or self.page.current != self.key:
            return
        if not local_only or self.w.xmltv.is_loaded():
            self._refresh_channels()
            self._fetch_sport(local_only=local_only)
        if focused:
            self.page.focus_into()

    def _sport_ok(self, ev, gen: int) -> None:
        from . import tv_sport

        def current() -> bool:
            return (not sip.isdeleted(self) and gen == self._sport_gen
                    and self.page.current == self.key and getattr(self.w, "_tv_on", True)
                    and self._sport_current() and tv_sport.allowed(self.w, ev))

        tv_sport.activate(self.w, ev, tv_sport.preferences(self.w), current)

    def focused_item(self, cur: QWidget | None) -> dict | None:
        if isinstance(cur, TvTile) and isinstance(cur.payload, tuple) and cur.payload[0] == "sport":
            from . import tv_sport
            _, ev, gen = cur.payload
            if gen == self._sport_gen and self._sport_current() and tv_sport.allowed(self.w, ev):
                return ev.channel
            return None
        return super().focused_item(cur)

    def _fetch_server(self) -> None:
        """Ask the window what the paired home server plays (nothing is
        asked without one), for the shelf at the top."""
        ask = getattr(self.w, "_hs_tv_rows", None)
        shelf = self._server
        if ask is None or shelf is None or sip.isdeleted(shelf):
            return
        self._server_gen += 1
        gen = self._server_gen
        ask(lambda got, gen=gen: self._server_in(gen, got))

    def _server_in(self, gen: int, got) -> None:
        """The server's broadcasts this computer may join, as tiles: laid
        out again only when they changed, else their words in place - the
        focus stays where it is, and goes to the tile in its place (else
        into the screen) where the one it was on went."""
        shelf = self._server
        if (gen != self._server_gen or sip.isdeleted(self) or shelf is None
                or sip.isdeleted(shelf)):
            return
        title, rows = got if got else ("", [])
        from .mw_home_tv import tv_key
        keys = tuple(tv_key(ch) for ch, _line, _said in rows)
        tiles = shelf.tiles()
        focus = self.page.focus_widget()
        at = tiles.index(focus) if focus in tiles else -1
        changed = keys != self._server_keys
        if changed:
            shelf.clear()
            for ch, line, said in rows:
                shelf.add(self._server_tile(ch, line, said))
            self._server_keys = keys
        else:
            for tile, (ch, line, said) in zip(tiles, rows, strict=False):
                tile.payload = ("server", ch)
                tile.set_text(ch.name, line)
                tile.setAccessibleName(tr("hsw_join", channel=ch.name))
                tile.setAccessibleDescription(said)
        shelf.title.setText(title)
        shelf.setVisible(bool(rows))
        if changed and at >= 0:
            now = shelf.tiles()
            if now:
                self.page.set_focus(now[min(at, len(now) - 1)])
            elif self.page.current == self.key:
                self.page.focus_into()

    def _server_tile(self, ch, line: str, said: str) -> TvTile:
        tile = TvTile(ch.name, line, w=300, h=170, kind="logo")
        tile.payload = ("server", ch)
        # OK joins it: said so, as the card's Join is.
        tile.setAccessibleName(tr("hsw_join", channel=ch.name))
        tile.setAccessibleDescription(said)
        tile.clicked.connect(self._clicked)
        # Drawn as the app draws a channel without a logo of its own - its
        # letters on an accent of the theme -, the channel's logo over it
        # where this computer's lists have one.
        from zlib import crc32

        from ..core import drawn_art
        from .media_cards import initials_of
        colour = DRAWN_ACCENTS[crc32(ch.name.encode("utf-8", "replace")) % len(DRAWN_ACCENTS)]
        _set_image(tile, drawn_art.address("logo", initials_of(ch.name, 2), colour), self.w.logos)
        logo = getattr(self.w, "_hs_tv_logo", None)
        if logo is not None:
            logo(ch, lambda url, tile=tile: None if sip.isdeleted(tile)
                 else _set_image(tile, url, self.w.logos))
        return tile

    def _clicked(self) -> None:
        tile = self.sender()
        if isinstance(tile, TvTile) and isinstance(tile.payload, tuple):
            self.page.run(tile.payload)

    def _refresh_channels(self) -> None:
        """The guide is in: each channel tile says what is on, in place -
        the focus stays where it is."""
        for shelf in self.shelves:
            if sip.isdeleted(shelf) or shelf is self._sport:
                continue        # an event's line is its own time, not what is on now
            for tile in shelf.tiles():
                payload = tile.payload
                if isinstance(payload, tuple) and payload and payload[0] == "channel":
                    on, _next, frac = now_next(self.w, payload[1])
                    tile.progress = frac
                    tile.set_text(tile.title, on)

    def guide_in(self) -> None:
        self.sport_changed(local_only=False)

    def focusables(self) -> list[QWidget]:
        out: list[QWidget] = []
        for shelf in self.shelves:
            if not shelf.isHidden():
                out.extend(shelf.tiles())
        if self.empty_tile is not None and not self.empty_tile.isHidden():
            out.append(self.empty_tile)
        return out


class ChannelsScreen(TvScreen):
    """Categories on the left, the chosen one's channels on the right with
    what is on now and next."""

    key = "channels"

    def __init__(self, page: "TvPage") -> None:
        super().__init__(page)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(px(30))
        left = QVBoxLayout()
        left.addWidget(self._title(tr("tv_categories")))
        self.cats = TvList(logos=False, row_h=78)
        self.cats.setAccessibleName(tr("tv_categories"))
        left.addWidget(self.cats, 1)
        lay.addLayout(left, 3)
        right = QVBoxLayout()
        self.head = self._title("")
        right.addWidget(self.head)
        self.chans = TvList(loader=self.w.logos, sub_fn=self._sub)
        self.chans.setAccessibleName(tr("sa_group_channels"))
        right.addWidget(self.chans, 1)
        self.note = self._note(tr("status_loading_channels"))
        right.addWidget(self.note)
        lay.addLayout(right, 7)
        self._loaded = False
        # The categories or a category's channels on their way: the guide
        # waits for them (lineup_pending).
        self._reading = False
        self._gen = 0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.load_channels)
        self.cats.selectionModel().currentChanged.connect(self._cat_moved)

    def _sub(self, it: dict):
        on, nxt, frac = now_next(self.w, it)
        return "   ·   ".join(x for x in (on, nxt) if x), frac

    def guide_in(self) -> None:
        """The guide is in: the rows ask for now and next as they paint."""
        self.chans.viewport().update()

    def enter(self) -> None:
        if getattr(self.w, "_offline", lambda: False)():
            # Offline mode: every channel needs the network - said, never a
            # spinner; read again once it is back (rebuild).
            self._loaded = False
            self._reading = False
            self.cats.set_items([], "cat")
            self.chans.set_items([], "live")
            self.head.setText("")
            self.note.setText(tr("offline_tv"))
            self.note.show()
            return
        # A source that did not answer the last time is asked again as the
        # screen is opened (its categories always hold All).
        if not self._loaded or not (self.cats.count() or self._reading):
            self._loaded = True
            self._reading = True
            self.note.setText(tr("status_loading_channels"))
            self.note.show()
            self.read_source(self.w.client.live_categories, self._cats_in, self._failed)
        else:
            self.chans.viewport().update()

    def lineup_pending(self) -> bool:
        """For the guide: the channels on show read first when Channels was
        never opened - as opening it reads them - and whether they are still
        on their way. Once they are in, the guide is told (_tell_guide)."""
        if not self._loaded:
            self.enter()
        return self._reading

    def _tell_guide(self) -> None:
        """The channels on show are in (or could not be read): the guide on
        screen, waiting for them, made of them now."""
        guide = self.page.screens.get("guide")
        if guide is not None and self.page.current == getattr(guide, "key", None):
            guide.enter()

    def rebuild(self) -> None:
        """Another profile (mw_profiles): its categories and channels, read
        again - never what the one before was let see."""
        self._loaded = False
        self._reading = False
        self._gen += 1
        self._timer.stop()
        self.cats.set_items([], "cat")
        self.chans.set_items([], "live")
        self.head.setText("")
        self.note.setText(tr("status_loading_channels"))
        self.note.show()
        if self.page.current == self.key:
            self.enter()

    def _failed(self, msg) -> None:
        log.info("tv: channels did not load: %s", msg)
        self.note.setText(tr("detail_epg_failed"))
        self.note.show()
        self._reading = False
        self._tell_guide()

    def _cats_in(self, cats) -> None:
        w = self.w
        rows: list[dict] = []
        if w._favorite_channels():
            rows.append({"name": tr("nav_favorites"), "_cat": "__fav__", "_look": Look("star")})
            # The channel folders under it, each with its icon, in the
            # person's order (ui/mw_favorites.py).
            for name, look in getattr(w, "_favorite_channel_folders", list)():
                rows.append({"name": name, "_cat": FAV_PREFIX + name, "_look": look})
        rows.append({"name": tr("cat_all"), "_cat": None})
        unlocked = w.parental.session_unlocked
        kids = _kids(w)
        # In the order the window's lists have them (#72).
        order = getattr(w, "_ordered_categories", None)
        for c in (order(list(cats or []), "live") if callable(order) else cats or []):
            cid = c.get("category_id")
            if w.overrides.is_hidden("live", cid):
                continue
            if w.overrides.is_locked("live", cid) and not unlocked:
                continue
            name = w.overrides.display_name("live", cid, c.get("category_name", "?"))
            if kids and not _cat_ok(w, "live", cid, name, c.get("category_name")):
                continue
            rows.append({"name": name, "_cat": cid})
        # Favorites first when there are some, else the category the window's
        # TV list was last on, else the first real category, else All. The
        # provider's first is often a heading or its info channels, with no
        # guide - the guide opened on them showed nothing.
        start = 0
        if rows[0].get("_cat") != "__fav__":
            start = self._window_category(rows)
        else:
            start = self._remembered_fav(rows)
        self.cats.set_items(rows, "cat", start)
        self.load_channels()

    def _remembered_fav(self, rows: list[dict]) -> int:
        """The favourite folder last opened here, while it is still listed,
        else ★ Favourites."""
        want = getattr(self, "_fav_folder", "")
        return next((i for i, r in enumerate(rows) if want and r.get("_cat") == want), 0)

    def _window_category(self, rows: list[dict]) -> int:
        """The row of the category the window's TV list was last on (its
        id as an int or a str alike), else the first real category's."""
        last = getattr(self.w, "_last_cat", None)
        if isinstance(last, dict) and "live" in last:
            want = last["live"]
            for i, r in enumerate(rows):
                cid = r.get("_cat")
                if cid == want or (cid is not None and want is not None
                                   and not isinstance(want, tuple) and str(cid) == str(want)):
                    return i
        return next((i for i, r in enumerate(rows) if r.get("_cat") is not None), 0)

    def _cat_moved(self, *_a) -> None:
        self._timer.start()

    def load_channels(self) -> None:
        self._timer.stop()
        cat = self.cats.current_item()
        if cat is None:
            self._reading = False
            self._tell_guide()
            return
        self._gen += 1
        gen = self._gen
        self.head.setText(str(cat.get("name") or ""))
        w = self.w
        if cat.get("_cat") == "__fav__":
            self._chans_in((gen, list(w._favorite_channels())))
            return
        if isinstance(cat.get("_cat"), str) and cat["_cat"].startswith(FAV_PREFIX):
            self._fav_folder = cat["_cat"]
            self._chans_in((gen, list(w._favorite_channels(cat["_cat"][len(FAV_PREFIX):]))))
            return
        self._reading = True
        self.note.setText(tr("status_loading_channels"))
        self.note.show()
        client, cid = w.client, cat.get("_cat")
        keep = w._catalog_filter("live")
        hidden = w._channel_hidden
        kids = _kids(w)

        def work():
            return gen, [c for c in (client.live_streams(cid) or [])
                         if c.get("stream_id") is not None and keep(c)
                         and not hidden(c, "live") and not (kids and adult_item(c))]

        self.read_source(work, self._chans_in, self._failed)

    def _chans_in(self, got) -> None:
        gen, rows = got
        if gen != self._gen or sip.isdeleted(self):
            return
        rows = list(rows or [])
        self.chans.set_items(rows, "live", self._playing_row(rows))
        self.note.setVisible(not rows)
        if not rows:
            self.note.setText(tr("tv_nothing_here"))
        self._reading = False
        self._tell_guide()

    def _playing_row(self, rows: list) -> int:
        key = getattr(self.w, "_playing_key", None)
        for i, it in enumerate(rows):
            if key is not None and it.get("stream_id") == key:
                return i
        return 0

    def focusables(self) -> list[QWidget]:
        out: list[QWidget] = [self.cats]
        if self.chans.count():
            out.append(self.chans)
        return out

    def activate(self, cur: QWidget) -> None:
        if cur is self.cats:
            if self._timer.isActive():
                self.load_channels()
            if self.chans.count():
                self.page.set_focus(self.chans)
        elif cur is self.chans:
            it = self.chans.current_item()
            if it:
                self.page.run(("channel", it, self.chans.items()))

    def back(self, cur: QWidget | None) -> bool:
        if cur is self.chans:
            self.page.set_focus(self.cats)
            return True
        return False

    def lineup(self) -> tuple[str, list] | None:
        """The channels on show, for the guide."""
        if self.chans.count():
            cat = self.cats.current_item() or {}
            return str(cat.get("name") or ""), self.chans.items()
        return None


class OptionsScreen(TvScreen):
    """What matters on a TV: the sound and subtitles of what plays, its
    speed (only for what has a length or plays from the archive - OK steps
    round the speeds, greyed with the reason while Watch together's room
    keeps it at normal), recording it, the sleep timer, the posters' size (Movies and Series
    here: Smaller, Normal, Larger - OK steps through them, the phone's
    remote too), starting in TV mode, and leaving it.
    Record is the player's record button's (ui/mw_tv.py ``_tv_record``):
    only while a live channel plays, and while it records, Stop recording
    with how long it has run. While what plays is the paired home server's,
    what can be done about it - watch only here or show it on the server
    too, stop it on the server; Stop waiting while the window waits for the
    server - as tiles with the server's name under them (the window's
    ``_tv_server_tiles``: the choices of the pill over the picture, which a
    remote cannot press). The tiles scroll when the screen has less
    room than they need (two profiles, a small screen)."""

    key = "settings"
    SLEEP_STEPS = (0, 15, 30, 45, 60, 90, 120)
    #: How often Record's time is said again while the screen shows.
    REC_TICK_MS = 10_000

    def __init__(self, page: "TvPage") -> None:
        super().__init__(page)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.area.setStyleSheet("background: transparent;")
        lay.addWidget(self.area)
        canvas = QWidget()
        canvas.setStyleSheet("background: transparent;")
        body = QVBoxLayout(canvas)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(px(6))
        self.tiles: dict[str, TvTile] = {}
        for key, label in (("source", tr("strm_source")),
                           ("audio", tr("opt_audio_track")),
                           ("subtitles", tr("opt_subtitles")),
                           ("whisper", tr("whisper_title")),
                           ("server1", tr("hs_title")),
                           ("server2", tr("hs_title")),
                           ("record", tr("rec_record")),
                           ("sleep", tr("opt_sleep_timer")),
                           ("speed", tr("opt_speed")),
                           ("posters", tr("tv_poster_size")),
                           ("profile", tr("profile_who")),
                           ("start", tr("tv_start_in")),
                           ("exit", tr("tv_exit"))):
            tile = TvTile(label, w=1100, h=96, kind="option")
            # Narrower where the screen is: the area scrolls down, never sideways.
            tile.set_width(tile.width(), shrink=True)
            tile.payload = ("option", key)
            tile.clicked.connect(self._clicked)
            body.addWidget(tile)
            self.tiles[key] = tile
            if key.startswith("server") or key == "whisper":
                tile.hide()             # only while there is one: the server's stream, a file
        self.sources = TvList(logos=False, row_h=78)
        self.sources.setAccessibleName(tr("strm_source"))
        self.sources.setMaximumWidth(self.tiles["source"].maximumWidth())
        self.sources.clicked.connect(lambda _index: self.activate(self.sources))
        self.sources.hide()
        body.insertWidget(1, self.sources)
        self.note = self._note("")
        body.addWidget(self.note)
        body.addStretch(1)
        self.area.setWidget(canvas)
        self._rec_timer = QTimer(self)
        self._rec_timer.setInterval(self.REC_TICK_MS)
        self._rec_timer.timeout.connect(self._rec_tick)

    def enter(self) -> None:
        self.refresh()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._rec_timer.start()

    def hideEvent(self, e) -> None:
        self.sources.hide()
        super().hideEvent(e)
        self._rec_timer.stop()

    def _rec_tick(self) -> None:
        if not self.isVisible():
            self._rec_timer.stop()
            return
        self.refresh_rec()

    def refresh_rec(self) -> None:
        """Record's tile as it is now: Record and the channel, Stop
        recording with its minutes and what it records, or not to be
        pressed (nothing live plays)."""
        get = getattr(self.w, "_tv_rec_tile", None)
        title, sub, on = get() if callable(get) else (tr("rec_record"), "", False)
        tile = self.tiles["record"]
        tile.set_text(title, sub)
        tile.setEnabled(on)

    def refresh(self) -> None:
        w = self.w
        self.refresh_source()
        playing = w._tv_has_picture()
        for key in ("audio", "subtitles"):
            tile = self.tiles[key]
            tile.setEnabled(playing)
            tile.set_text(tile.title, w._tv_track_label(key) if playing else "")
        self.refresh_speed()
        self.refresh_server()
        self.refresh_rec()
        self.refresh_whisper()
        self.note.setText("" if playing else tr("tv_nothing_playing"))
        mins = w._tv_sleep_minutes()
        self.tiles["sleep"].set_text(self.tiles["sleep"].title,
                                     tr("opt_minutes", n=mins) if mins else tr("opt_off"))
        self.tiles["sleep"].setEnabled(playing)
        on = w.settings.value("tv_mode_start", "false") == "true"
        self.tiles["start"].set_text(self.tiles["start"].title,
                                     tr("option_on") if on else tr("option_off"))
        size = view_size.tv_mode_size(w.settings)
        self.tiles["posters"].set_text(self.tiles["posters"].title, tr(f"tv_poster_{size}"))
        # Who is watching: only with two profiles or more.
        prof = w._profile() if getattr(w, "_profile_many", lambda: False)() else None
        self.tiles["profile"].setVisible(prof is not None)
        if prof is not None:
            self.tiles["profile"].set_text(self.tiles["profile"].title, prof.name)
        # Leaving: its key on a keyboard beside it (Ctrl+Shift+T).
        key = getattr(w, "_tv_leave_key_text", lambda: "")()
        self.tiles["exit"].set_text(self.tiles["exit"].title, key)

    def refresh_whisper(self) -> None:
        """Subtitles from the sound: only while a video file of this
        computer plays or subtitles are being made (ui/mw_whisper.py's
        ``_whisper_tv_tile``) - the speech model under it, or how far the
        work has come, and not to be pressed meanwhile."""
        get = getattr(self.w, "_whisper_tv_tile", None)
        try:
            shown, sub, on = get() if callable(get) else (False, "", False)
        except Exception:
            shown, sub, on = False, "", False
        tile = self.tiles["whisper"]
        was = not tile.isHidden()
        tile.set_text(tile.title, sub)
        tile.setVisible(shown)
        tile.setEnabled(shown and on)
        focused = getattr(self.page, "focus_widget", None)
        if was and (tile.isHidden() or not tile.isEnabled()) and callable(focused) \
                and focused() is tile:
            self.page.set_focus(self.tiles["subtitles"] if self.tiles["subtitles"].isEnabled()
                                else self.tiles["exit"])

    def refresh_source(self) -> None:
        tile = self.tiles["source"]
        store = getattr(self.w, "playlist_store", None)
        tile.setVisible(bool(store and len(store.playlists()) > 1))
        name = getattr(self.w, "_tv_source_name", lambda: "")()
        pending = getattr(self.w, "_tv_switching", "")
        tile.set_text(tile.title, tr("status_connecting", name=pending) if pending else name)
        if tile.isHidden() or pending:
            self.sources.hide()

    def _choose_source(self) -> None:
        if not self.sources.isHidden():
            self.back(self.sources)
            return
        store = self.w.playlist_store
        if not store or getattr(self.w, "_tv_switching", ""):
            return
        rows = []
        at = 0
        for pl in store.playlists():
            active = pl["id"] == store.active_id
            if active:
                at = len(rows)
            # Only the display name and opaque ID belong in the picker.
            rows.append({"name": ("✓  " if active else "") + (pl.get("name") or "?"),
                         "id": pl["id"]})
        if len(rows) < 2:
            self.refresh_source()
            return
        self.sources.setFixedHeight(px(self.sources.ROW_H) * min(4, len(rows)))
        self.sources.show()
        self.sources.set_items(rows, "cat", at)
        self.page.set_focus(self.sources)
        reveal(self.sources)

    def move(self, cur: QWidget, direction: str) -> bool:
        if cur is not self.sources:
            return super().move(cur, direction)
        if not self.sources.step(direction) and direction in ("up", "down"):
            self.back(cur)
        return True

    def back(self, cur: QWidget | None) -> bool:
        if self.sources.isHidden():
            return False
        self.sources.hide()
        self.page.set_focus(self.tiles["source"])
        return True

    def activate(self, cur: QWidget) -> None:
        if cur is not self.sources or self.sources.isHidden():
            return
        row = self.sources.current_item()
        self.back(cur)
        store = self.w.playlist_store
        if (row and store and row["id"] != store.active_id and store.get(row["id"])
                and not self.w._profile_locked()):
            self.w.switch_playlist(row["id"], from_tv=True)

    def refresh_speed(self) -> None:
        """Speed's tile: only where a speed is offered (media/speed.py), the
        speed in force under it - or, greyed, why it cannot change now."""
        get = getattr(self.w, "_tv_speed_tile", None)
        shown, sub, on = get() if callable(get) else (False, "", False)
        tile = self.tiles["speed"]
        tile.setVisible(shown)
        tile.setEnabled(shown and on)
        tile.set_text(tile.title, sub)

    def refresh_server(self) -> None:
        """The home server's tiles: one per choice the window has for what
        plays from it now (at most two), hidden with none."""
        get = getattr(self.w, "_tv_server_tiles", None)
        try:
            rows = list(get())[:2] if callable(get) else []
        except Exception:
            rows = []
        self._server_acts = [row[3] for row in rows]
        for i, key in enumerate(("server1", "server2")):
            tile = self.tiles[key]
            was = not tile.isHidden()
            if i < len(rows):
                words, sub, on, _fn = rows[i]
                tile.set_text(words, sub)
                tile.setEnabled(bool(on))
                tile.setVisible(True)
            else:
                tile.setVisible(False)
            focused = getattr(self.page, "focus_widget", None)
            if was and tile.isHidden() and callable(focused) and focused() is tile:
                # The focus never rests on a tile that went.
                self.page.set_focus(self.tiles["audio"] if self.tiles["audio"].isEnabled()
                                    else self.tiles["exit"])

    def _clicked(self) -> None:
        tile = self.sender()
        if not isinstance(tile, TvTile) or not isinstance(tile.payload, tuple):
            return
        key, w = tile.payload[1], self.w
        if key == "source":
            self._choose_source()
            return
        self.sources.hide()
        if key in ("server1", "server2"):
            acts = getattr(self, "_server_acts", [])
            i = int(key[-1]) - 1
            if i < len(acts):
                # Its question after this press is done, as Record's.
                QTimer.singleShot(0, acts[i])
            return
        if key in ("audio", "subtitles"):
            w._tv_cycle_track(key)
        elif key == "speed":
            w._tv_speed_next()
        elif key == "sleep":
            mins = w._tv_sleep_minutes()
            nxt = next((m for m in self.SLEEP_STEPS if m > mins), 0)
            w._tv_set_sleep(nxt)
        elif key == "start":
            on = w.settings.value("tv_mode_start", "false") == "true"
            w.settings.setValue("tv_mode_start", "false" if on else "true")
        elif key == "posters":
            w.settings.setValue(view_size.TV_MODE_KEY,
                                view_size.tv_mode_next(view_size.tv_mode_size(w.settings)))
        elif key == "exit":
            QTimer.singleShot(0, w.exit_tv_mode)
            return
        elif key == "whisper":
            # Its question (the model's download) after this press is done,
            # as Record's.
            QTimer.singleShot(0, w._whisper_tv_make)
            return
        elif key == "record":
            # Its questions after this press is done: a press from the
            # phone (tv_command) gets its answer at once, never one held
            # until the question on the TV is answered.
            QTimer.singleShot(0, w._tv_record)
            return
        elif key == "profile":
            self.page.show_screen("profiles")
            return
        self.refresh()

    def focusables(self) -> list[QWidget]:
        if not self.sources.isHidden():
            return [self.sources]
        return [t for t in self.tiles.values() if t.isEnabled() and not t.isHidden()]


def _minutes_left(it: dict) -> int:
    try:
        pos = float(it.get("_resume_pos") or 0)
        dur = float(it.get("_resume_dur") or 0)
    except (TypeError, ValueError):
        return 0
    return max(1, round((dur - pos) / 60)) if dur > pos > 0 else 0


def _art(w, it: dict, kind: str):
    ctx = it.get("_series_ctx") or {}
    raw = (it.get("cover") or it.get("stream_icon")
           or ctx.get("cover") or ctx.get("stream_icon"))
    try:
        return w.cover.cover_url(it, kind) or raw
    except Exception:
        return raw


# -- the page ----------------------------------------------------------------------------

#: How often the page draws its clock again under gamescope (#50).
WAKE_MS = 1000


def under_gamescope(env=None) -> bool:
    """Whether the app runs under gamescope - Steam's Gaming Mode, or
    gamescope started by hand: its own Wayland display named, or the desktop
    it says it is."""
    env = os.environ if env is None else env
    if env.get("GAMESCOPE_WAYLAND_DISPLAY"):
        return True
    desk = str(env.get("XDG_CURRENT_DESKTOP") or "")
    return any(part.strip().lower() == "gamescope" for part in desk.split(":"))


class TvPage(QWidget):
    """TV mode's whole window: the tabs, the screen under them, what the
    colour keys do. ``handle`` takes an action while no picture shows."""

    TABS: tuple[tuple[str, str], ...] = (
        ("home", "nav_home"), ("channels", "fav_channels"), ("guide", "nav_guide"),
        ("vod", "nav_movies"), ("series", "nav_series"), ("library", "local_place_library"),
        ("search", "tv_search"), ("settings", "tv_options"))
    # The share of the screen kept clear at each edge: a TV's overscan.
    SAFE = 0.045

    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.setObjectName("TvPage")
        screen = QApplication.primaryScreen()
        set_unit(screen.geometry().height() if screen is not None else 1080)
        self.setAutoFillBackground(True)
        self.setStyleSheet(f"#TvPage {{ background: {P['bg']}; }}")
        outer = QVBoxLayout(self)
        outer.setSpacing(px(22))
        self._outer = outer
        # What plays behind the page, in a row of its own above the tabs
        # (beside them it pushed the row off a 1080p screen): OK on it is
        # the picture again, so are Play and Back. As wide as its words up
        # to the page's, then cut at the end; hidden, it takes no room.
        self.now = a11y.words_later(TvTile("", w=150, h=64, kind="tab"))   # what plays, once it does
        self.now.payload = ("now",)
        self.now.clicked.connect(self._now_clicked)
        self.now.hide()
        outer.addWidget(self.now, 0, Qt.AlignmentFlag.AlignLeft)
        head = QHBoxLayout()
        head.setSpacing(px(6))
        self.tabs: list[TvTile] = []
        for key, label in self.TABS:
            text = tr(label)
            tab = TvTile(text, w=150, h=64, kind="tab")
            # Give up padding first on a narrow TV, before the tabs overlap
            # the source name or clock.
            tab.setMinimumWidth(px(80))
            tab.payload = ("tab", key)
            tab.clicked.connect(self._tab_clicked)
            head.addWidget(tab)
            self.tabs.append(tab)
        head.addStretch(1)
        # The source the screens show, muted beside the clock - a household
        # with several sources sees which one it is on (cut when long).
        self.source_lbl = QLabel("")
        self.source_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.source_lbl.setFont(font(24))
        self.source_lbl.setStyleSheet(f"color:{P['muted']};")
        self.source_lbl.hide()
        head.addWidget(self.source_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addSpacing(px(20))
        self.clock = QLabel("")
        self.clock.setFont(font(34, bold=True))
        self.clock.setStyleSheet(f"color:{P['text2']};")
        head.addWidget(self.clock)
        outer.addLayout(head)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        foot = QHBoxLayout()
        # A pad's shoulders switch the tabs here (#49): said beside the
        # colour keys while one is in use (over the picture they are the
        # channel, and the info bar leaves them out).
        self.legend = ColourLegend({**self.legend_labels(), "tabs": tr("tv_key_tabs")})
        foot.addWidget(self.legend, 1)
        self.hint = QLabel(tr("tv_hint"))
        self.hint.setFont(font(22))
        self.hint.setStyleSheet(f"color:{P['muted']};")
        foot.addWidget(self.hint)
        outer.addLayout(foot)
        self.flash_lbl = QLabel("", self)
        self.flash_lbl.setTextFormat(Qt.TextFormat.PlainText)   # a title's name in it
        self.flash_lbl.setFont(font(34, bold=True))
        self.flash_lbl.setStyleSheet(
            f"background:{P['accent']}; color:{P['on_accent']};"
            f" border-radius:{px(14)}px; padding:{px(10)}px {px(24)}px;")
        self.flash_lbl.hide()
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self.flash_lbl.hide)
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(15_000)
        self._clock_timer.timeout.connect(self._tick)
        # While TV mode shows only (the clock put right as it shows): the
        # page stays made once TV mode is left (docs/PERFORMANCE.md).
        WhileShown(self, self._clock_timer, self._tick)
        # Under gamescope (Steam's Gaming Mode) a still page is never sent
        # to the stream again, nor Steam's menu over it, until the app draws
        # something new (gamescope's paint_pipewire, ValveSoftware/gamescope
        # #2125): the clock drawn again, as it is, once a second while the
        # page shows (#50). Nowhere else. It stays beside #53's drawing from
        # Leave to Enter (ui/gamescope_wake.py): with Steam's input focus
        # stuck on its own window no Leave comes, and this alone helps.
        self._wake_timer: QTimer | None = None
        if under_gamescope():
            self._wake_timer = QTimer(self)
            self._wake_timer.setInterval(WAKE_MS)
            self._wake_timer.timeout.connect(self.clock.update)
            WhileShown(self, self._wake_timer)
        self.screens: dict[str, TvScreen] = {}
        self.current = ""
        self._focus: QWidget | None = None
        self._last: dict[str, QWidget] = {}
        # Shown from the picture for a look (the guide's key over it): Back
        # returns to the picture (ui/mw_tv.py _tv_browse).
        self.picture_back = False
        self._tick()
        self.refresh_source()
        self._place_margins()

    # -- layout ------------------------------------------------------------------------

    @staticmethod
    def legend_labels() -> dict[str, str]:
        """What each colour key does (the phone remote's page says it too)."""
        return {"red": tr("tv_key_fav"), "green": tr("nav_guide"),
                "yellow": tr("tv_search"), "blue": tr("tv_options")}

    def _place_margins(self, size: QSize | None = None) -> None:
        w = max(1, size.width() if size is not None else self.width())
        h = max(1, size.height() if size is not None else self.height())
        mx, my = int(w * self.SAFE), int(h * self.SAFE)
        if self._outer.contentsMargins() != QMargins(mx, my, mx, my):
            self._outer.setContentsMargins(mx, my, mx, my)

    def prepare(self, size: QSize) -> None:
        """Laid out for *size* now - its safe margins and every layout in it
        - so that the page is drawn complete the first time it is drawn."""
        if size.isEmpty():
            return
        self._place_margins(size)
        if self.size() != size:
            self.resize(size)
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        lay = self.layout()
        if lay is not None:
            lay.activate()
        self._place_flash()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._place_margins()
        self._size_source(self.source_lbl.accessibleName())
        self._place_flash()

    def _tick(self) -> None:
        self.clock.setText(time.strftime("%H:%M"))
        self.refresh_now()

    def refresh_now(self) -> None:
        """The Now playing row: shown, with what plays, while a stream goes
        on behind the page; the hint at the foot says how to get back."""
        w = self.window
        title = w._tv_now_title() if w._tv_has_picture() else ""
        playing = bool(title)
        if playing:
            text = f"\u25b6  {title}"
            if text != self.now.title:
                self.now.set_text(text)
                ring = px(TvTile.RING)
                words = QFontMetrics(font(28, bold=True)).horizontalAdvance(text)
                self.now.set_width(words + px(56) + 2 * ring, shrink=True)
        elif self.focus_widget() is self.now:
            self._to_current_tab()
        self.now.setVisible(playing)
        self.hint.setText(self.hint_text(playing))
        self._place_flash()

    def hint_text(self, playing: bool) -> str:
        """The foot's hint: what OK and Back do here - and, but for a look
        from the picture (Back returns to it), how TV mode is left."""
        if playing and self.picture_back:
            return tr("tv_hint_playing")
        return f"{tr('tv_hint_now') if playing else tr('tv_hint')} · {tr('tv_hint_leave')}"

    def now_shown(self) -> bool:
        return not self.now.isHidden()

    #: The widest the source's name grows beside the clock.
    SOURCE_W = 420

    def refresh_source(self) -> None:
        """The source's name beside the clock, as it is now ("" hides it)."""
        get = getattr(self.window, "_tv_source_name", None)
        name = get() if callable(get) else ""
        self.source_lbl.setAccessibleName(name)
        self.source_lbl.setVisible(bool(name))
        self._size_source(name)
        options = self.screens.get("settings")
        if isinstance(options, OptionsScreen):
            options.refresh_source()

    def refresh_server(self) -> None:
        """What the window can do about the home server's stream changed:
        Options' tiles for it, when that screen was made."""
        options = self.screens.get("settings")
        if isinstance(options, OptionsScreen):
            options.refresh_server()

    def _size_source(self, name: str) -> None:
        lbl = self.source_lbl
        room = min(px(self.SOURCE_W), max(px(190), self.width() // 5))
        text = QFontMetrics(lbl.font()).elidedText(name, Qt.TextElideMode.ElideRight, room)
        lbl.setText(text)
        lbl.setToolTip(plain_text(name) if text != name else "")

    def source_changed(self) -> None:
        """Discard the old provider's rows even on tabs that are not open."""
        self.window._tv_lineup = None
        home = self.screens.get("home")
        if isinstance(home, HomeScreen):
            home._lineup = None
        for scr in list(self.screens.values()):
            if hasattr(scr, "rebuild"):
                scr.rebuild()
        self.refresh_source()
        if self.isVisible() and self.current != "profiles":
            self.focus_into()

    def _to_current_tab(self) -> None:
        tab = self.tab(self.current)
        if tab is not None:
            self.set_focus(tab)
        else:
            self.focus_into()

    def _now_clicked(self) -> None:
        self.window._tv_picture()

    def flash(self, text: str, ms: int = 2000) -> None:
        """A word over the page's corner: a number typed, a favorite added."""
        lbl = self.flash_lbl
        room = int(self.width() * (1 - 2 * self.SAFE)) - 2 * px(24)
        lbl.setText("\n".join(
            QFontMetrics(lbl.font()).elidedText(line, Qt.TextElideMode.ElideRight, max(px(200), room))
            for line in text.split("\n")))
        self.flash_lbl.adjustSize()
        self._place_flash()
        self.flash_lbl.show()
        self.flash_lbl.raise_()
        self._flash_timer.start(max(500, ms))

    def _place_flash(self) -> None:
        lbl = self.flash_lbl
        mx, my = int(self.width() * self.SAFE), int(self.height() * self.SAFE)
        top = my + px(84)               # under the tabs
        if self.now_shown():
            top += self.now.height() + self._outer.spacing()
        lbl.move(self.width() - mx - lbl.width(), top)

    # -- screens -----------------------------------------------------------------------

    def screen(self, key: str) -> TvScreen:
        scr = self.screens.get(key)
        if scr is None:
            from .tv_screens import GuideScreen, MediaScreen, SearchScreen
            if key in ("vod", "series"):
                scr = MediaScreen(self, key)
            elif key == "profiles":
                from .profiles_ui import tv_profiles_screen
                scr = tv_profiles_screen(self)
            elif key == "library":
                from .tv_library import LibraryScreen
                scr = LibraryScreen(self)
            else:
                kind = {"channels": ChannelsScreen, "guide": GuideScreen,
                        "search": SearchScreen, "settings": OptionsScreen}.get(key, HomeScreen)
                scr = kind(self)
            self.screens[key] = scr
            self.stack.addWidget(scr)
        return scr

    def guide_in(self) -> None:
        """The programme guide came in: the screens made so far show what is
        on (they never load it themselves - ``now_next``)."""
        for scr in list(self.screens.values()):
            fn = getattr(scr, "guide_in", None)
            if callable(fn) and not sip.isdeleted(scr):
                fn()

    def show_screen(self, key: str, focus: bool = True) -> TvScreen:
        scr = self.screen(key)
        self.current = key
        self.stack.setCurrentWidget(scr)
        for tab in self.tabs:
            tab.current = tab.payload == ("tab", key)
            tab.update()
        scr.enter()
        if focus:
            self.focus_into()
        return scr

    def tab(self, key: str) -> TvTile | None:
        return next((t for t in self.tabs if t.payload == ("tab", key)), None)

    def step_tab(self, by: int) -> None:
        """The tab before (-1) or after (1) the one shown - a game
        controller's shoulders, as console apps have them (#49) - round from
        the last to the first and from the first to the last (#58), as Steam's
        Big Picture's top menu does. A pad's shoulder acts once per press
        (core/tv_input.PAD_REPEATS), so a held one never spins round them.
        The focus stays on the tabs when it was there, else goes into the
        screen."""
        keys = [key for key, _label in self.TABS]
        if not keys:
            return
        if self.current in keys:
            i = (keys.index(self.current) + by) % len(keys)
        else:
            i = 0 if by > 0 else len(keys) - 1
        if keys[i] == self.current:
            return
        on_tabs = self.focus_widget() in self.tabs
        self.show_screen(keys[i], focus=not on_tabs)
        if on_tabs:
            tab = self.tab(keys[i])
            if tab is not None:
                self.set_focus(tab)

    def _tab_clicked(self) -> None:
        tab = self.sender()
        if getattr(self.window, "_profile_locked", lambda: False)():
            return          # who is watching first (a click, as handle's keys)
        if isinstance(tab, TvTile) and isinstance(tab.payload, tuple):
            self.show_screen(str(tab.payload[1]))

    # -- focus -------------------------------------------------------------------------

    def focus_widget(self) -> QWidget | None:
        """What has the focus in the page: Qt's own when it is in here,
        else the one last given it (a window not active yet)."""
        fw = QApplication.focusWidget()
        if fw is not None and self.isAncestorOf(fw):
            return fw
        f = self._focus
        if f is not None and not sip.isdeleted(f) and f.isVisibleTo(self) and self.isAncestorOf(f):
            return f
        return None

    def set_focus(self, w: QWidget | None) -> None:
        if w is None or sip.isdeleted(w):
            return
        self._focus = w
        w.setFocus(Qt.FocusReason.OtherFocusReason)
        if w not in self.tabs and w is not self.now and self.current:
            self._last[self.current] = w
        w.update()
        self.refresh_red()

    def _download_target(self) -> tuple | None:
        """What the red key downloads here, where it may be downloaded."""
        scr = self.screens.get(self.current)
        got = scr.download_target(self.focus_widget()) if scr is not None else None
        may = getattr(self.window, "_tv_dl_may", None)
        return got if got is not None and callable(may) and may(got) else None

    def refresh_red(self) -> None:
        """The red key's word: a favourite, on a film or a series its
        download."""
        self.legend.set_label("red", tr("dl_download") if self._download_target() is not None
                              else tr("tv_key_fav"))

    def focus_into(self) -> None:
        """The focus into the screen: where it was last, else its first
        element, else its tab."""
        scr = self.screens.get(self.current)
        if scr is None:
            return
        last = self._last.get(self.current)
        cands = scr.focusables()
        if last is not None and not sip.isdeleted(last) and last in cands:
            self.set_focus(last)
            return
        first = scr.first_focus()
        self.set_focus(first if first is not None else self.tab(self.current))

    def focusables(self) -> list[QWidget]:
        scr = self.screens.get(self.current)
        inside = [w for w in (scr.focusables() if scr else [])
                  if not sip.isdeleted(w) and w.isVisibleTo(self) and w.isEnabled()]
        head: list[QWidget] = [self.now] if self.now_shown() else []
        return head + list(self.tabs) + inside

    def _rect(self, w: QWidget) -> tv_nav.Rect:
        r = QRect(w.mapTo(self, QPoint(0, 0)), w.size())
        return (float(r.x()), float(r.y()), float(r.width()), float(r.height()))

    def move(self, direction: str) -> None:
        cur = self.focus_widget()
        if cur is None:
            self.focus_into()
            return
        scr = self.screens.get(self.current)
        if cur is self.now:
            # Alone in its row: Down to the screen's tab, nothing else.
            if direction == "down":
                self._to_current_tab()
            return
        if cur in self.tabs:
            if direction == "down":
                key = str(cur.payload[1]) if isinstance(cur.payload, tuple) \
                    and len(cur.payload) > 1 else self.current
                if key != self.current:
                    self.show_screen(key)
                else:
                    self.focus_into()
                return
            if direction == "up":
                if self.now_shown():
                    self.set_focus(self.now)
                return
            cands: list[QWidget] = list(self.tabs)
        else:
            if scr is not None and scr.move(cur, direction):
                return
            cands = [c for c in self.focusables() if c is not self.now]
            if direction != "up":
                # Only Up leaves a screen for its tabs.
                cands = [c for c in cands if c not in self.tabs]
        others = [w for w in cands if w is not cur]
        i = tv_nav.pick(self._rect(cur), [self._rect(w) for w in others], direction)
        target = others[i] if i is not None else None
        if cur not in self.tabs and (target in self.tabs or (target is None and direction == "up")):
            # Up out of a screen: to its own tab.
            target = self.tab(self.current)
        if target is not None:
            self.set_focus(target)

    # -- actions -----------------------------------------------------------------------

    def handle(self, action: str) -> bool:
        """An action while the page shows; False when it does nothing here."""
        if getattr(self.window, "_profile_locked", lambda: False)():
            # Who is watching first (a profile with a PIN at start): only
            # the profiles' tiles, the arrows between them and OK.
            if self.current != "profiles":
                self.show_screen("profiles")
            scr = self.screens.get("profiles")
            tiles = scr.focusables() if scr is not None else []
            cur = self.focus_widget()
            if action in ("left", "right") and tiles:
                i = tiles.index(cur) if cur in tiles else 0
                i = max(0, min(len(tiles) - 1, i + (1 if action == "right" else -1)))
                self.set_focus(tiles[i])
            elif action == "ok" and cur in tiles:
                cur.click()
            elif cur not in tiles and tiles:
                self.set_focus(tiles[0])
            return True
        if action in tv_nav.DIRECTIONS:
            self.move(action)
            return True
        cur = self.focus_widget()
        scr = self.screens.get(self.current)
        if action == "ok":
            if cur is None:
                self.focus_into()
            elif isinstance(cur, TvTile):
                cur.click()
            elif scr is not None:
                scr.activate(cur)
            return True
        if action == "back":
            self.back()
            return True
        if (action in ("menu", "guide", "green") and isinstance(cur, TvTile)
                and isinstance(cur.payload, tuple) and cur.payload[0] == "virtual"):
            self.window._virtual_tv_guide(cur.payload[1])
            return True
        if action in ("menu", "blue"):
            self.show_screen("settings")
            return True
        if action in ("green", "guide"):
            self.show_screen("guide")
            return True
        if action in ("yellow", "search"):
            self.show_screen("search")
            return True
        if action == "home":
            self.show_screen("home")
            return True
        if action in ("ch_up", "ch_down", "rewind", "fast_forward"):
            # A list by a page: a remote's Ch+/- and Page Up/Down, and a
            # pad's triggers - rewind and fast forward over the picture (#49).
            if scr is not None:
                scr.page_step(cur, "up" if action in ("ch_up", "rewind") else "down")
            return True
        if action in ("tab_prev", "tab_next"):
            self.step_tab(-1 if action == "tab_prev" else 1)
            return True
        if action in ("red", "fav"):
            it = scr.focused_item(cur) if scr is not None else None
            if it is not None:
                self.window._tv_toggle_favorite(it)
            elif (target := self._download_target()) is not None:
                self.window._tv_dl_menu(target)
            return True
        return False

    def back(self) -> None:
        """A step back inside the screen, else out of it: to the picture
        after a look from it (or from Now playing), else to Home - and on
        Home, Back asks to leave TV mode, and leaves it when pressed again.
        Back always leads out: never round between the page and the picture."""
        cur = self.focus_widget()
        scr = self.screens.get(self.current)
        if scr is not None and cur is not None and cur not in self.tabs \
                and cur is not self.now and scr.back(cur):
            return
        w = self.window
        if w._tv_has_picture() and (self.picture_back or cur is self.now):
            w._tv_picture()
            return
        if self.current != "home":
            self.show_screen("home")
            return
        self.set_focus(self.tab("home"))
        leave = getattr(w, "_tv_back_at_home", None)
        if callable(leave):
            leave()

    def run(self, payload: tuple) -> None:
        """What a tile stands for, done: play, open a series, a screen."""
        w = self.window
        what = payload[0]
        if what == "channel":
            w._tv_play_channel(payload[1], payload[2] if len(payload) > 2 else None)
        elif what == "virtual":
            w._virtual_tune(payload[1])
        elif what == "sport":
            home = self.screens.get("home")
            if isinstance(home, HomeScreen):
                home._sport_ok(payload[1], payload[2])
        elif what == "continue":
            w._tv_play_continue(payload[1])
        elif what == "movie":
            w._tv_play_movie(payload[1])
        elif what == "episode":
            w._tv_play_episode(payload[1], payload[2], payload[3])
        elif what == "series":
            scr = self.show_screen("series", focus=False)
            open_series = getattr(scr, "open_series", None)
            if open_series is not None:
                open_series(payload[1])
            self.focus_into()
        elif what == "screen":
            self.show_screen(str(payload[1]))
        elif what == "server":
            w._hs_tv_join(payload[1])

    def search_screen(self):
        """The search screen while it shows (keys type into it), else None."""
        scr = self.screens.get("search")
        return scr if self.current == "search" and hasattr(scr, "type") else None

    def restyle(self) -> None:
        self.setStyleSheet(f"#TvPage {{ background: {P['bg']}; }}")
        self.clock.setStyleSheet(f"color:{P['text2']};")
        self.source_lbl.setStyleSheet(f"color:{P['muted']};")
        self.hint.setStyleSheet(f"color:{P['muted']};")
        self.update()
