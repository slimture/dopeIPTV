"""The Music place in the window (``_MusicMixin``; ui/music_place.py draws
it, core/music.py sorts the songs): its own page in the middle pane, as
Downloaded's - mw_places' hooks ``_place_music_show`` and
``_place_music_refresh``.

What it shows: one's own music in Local files' folders - those the person
added, never a share the system mounted that nobody added (a NAS walked
whole over the network by itself) - as albums, artists and songs from the
files' own tags, and the queue. The index from the last run is shown at
once (core/music.load, on the pool); the folders are walked again on the
pool once a session and when it is shown again later than ``RESCAN_S``
after the last walk, a file's header read only when it is new or changed
(core/music.Scan), and written back once it changed. Nothing is fetched:
an album's cover is a picture in its folder, else the one in its files
(mw_local_library's ``_embedded_cover``, on the pool, once per folder).

Everything plays through the window's own queue (mw_queue): an album from
the song picked, an artist's albums one after another, Shuffle a shuffled
copy, every song from the one picked; Play next and Add to queue on every
card's menu. The queue section is the queue itself - its order dragged or
nudged, a song taken out, Clear queue - and what the old queue window was
(``open_queue`` opens it). My stations over it as on Radio. A kids profile
never has it (mw_profiles' ``_kids_never_places``).

Each section's list - Albums, Artists, Songs, Playlists, the queue, in
each library - is found where it was left: Back, its tab picked again (also
from inside an album, as Back to the list) and the other library picked
come back to where its list was scrolled and the card the keys were on
(``_mu_spots``, the session's). Now playing and the strip of music beside a
video open the song's album - from the queue too -, the queue only for a
song no album holds; a library still being read is waited for
(``_mu_jump_wait``, ``JUMP_WAIT_S``).

Beside one's own library the paired home server's, where it shares music
with this computer (ui/mw_music_server.py, a base of this mixin): each on
a shelf of its own (``_mu_shelves``), the one shown read through
``_mu_tracks``, ``_mu_lib`` and the rest; the folders' walk always fills
this computer's own. The server's playlists and stars are those of the
viewer this profile is there (ui/mw_music_viewer.py, a base too).
"""

from __future__ import annotations

import os
import random
import time
from functools import partial

from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QMenu

from ..core import music
from ..core.log import log
from ..core.workers import default_image_cache_dir, run_async
from ..i18n import tr
from .list_place import PlaceCard, line_of
from .music_place import SECTIONS, MusicPlace
from .mw_music_lists import MusicLists, ordered, song_id
from .mw_music_server import OWN, SERVER, MusicServer, Shelf, Sorted, server_song, shelved
from .mw_music_viewer import WHO_ROW, MusicViewer
from .widgets import submenu

#: The section shown, and the albums' and artists' Grid / List.
SECTION_KEY = "music_section"
VIEW_KEY = "music_view"
#: The folders walked again when the place is shown this long after the last walk.
RESCAN_S = 10 * 60
#: How often the first walk's words count on while nothing shows yet.
COUNT_MS = 1000
#: New songs of a walk under way are shown and kept after this long, then
#: twice as long each time, at most the last: a large share takes minutes.
PART_S, PART_MAX_S = 3.0, 60.0
#: How long one slice of a walk runs on the pool.
SLICE_S = 0.4
#: How long Now playing's way into Music waits for the song's library while
#: it is still being read (the index from before, a walk, the server's).
JUMP_WAIT_S = 20.0
#: How long Back waits for the page to be as tall as the place it was
#: scrolled to (`_mu_scroll_when`).
TOP_WAIT_MS = 1500


def _today() -> int:
    """Today as a day's number (core/music.py's away_after)."""
    return int(time.time() // 86400)


def length_text(seconds: float | None) -> str:
    """A song's length as "3:07", an hour and more as "1:02:07"; "" unknown."""
    if not seconds or seconds <= 0:
        return ""
    s = int(round(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def total_text(seconds: float) -> str:
    """An album's or a queue's length in minutes ("48 min"), hours past one."""
    minutes = max(0, int(round(seconds / 60)))
    if minutes >= 60:
        return tr("music_hours", h=minutes // 60, m=minutes % 60)
    return tr("music_minutes", n=minutes)


def count(key: str, n: int) -> str:
    """*key*'s words for *n*: its own `_one` for a single one."""
    return tr(f"{key}_one" if n == 1 else key, n=n)


def walk_words(scan: music.Scan) -> str:
    """The walk's words, with the folders and songs it has come to."""
    words, songs = [tr("music_walking")], len(scan.tracks)
    if scan.dirs > 1:
        words.append(tr("local_n_folders", n=scan.dirs))
    if songs:
        words.append(count("music_count_songs", songs))
    return " · ".join(words)


def track_row(t: music.Track, cover: str = "", key: str = "") -> dict:
    """A song as the window's queue and Now playing take it, *key* its song
    id where it is known; a song of the home server's (``_srv_song``) under
    its name in the app, no file's."""
    row = {"_path": t.path, "name": t.title, "_kind": "local", "_title": t.title,
           "_artist": t.artist or t.albumartist, "_album": t.album,
           "stream_icon": cover, "_music": True, "_seconds": t.length,
           "_song_id": key or song_id(t.path)}
    if server_song(t.path):
        # No file here to read tags from: the row says all there is.
        row["_srv_song"] = True
        row["_year"] = str(t.year or "")[:4]
    return row


class _MusicMixin(MusicLists, MusicViewer, MusicServer):
    _mu_page: MusicPlace | None = None
    #: The shelf shown: its songs, their index by song id, an album's songs,
    #: the library.
    _mu_tracks = shelved("tracks")
    _mu_index = shelved("index")
    _mu_inner = shelved("inner")
    _mu_lib = shelved("lib")

    # -- the page ---------------------------------------------------------------------------------

    def _mu_init(self) -> None:
        self._mu_shelves: dict[str, Shelf] = {OWN: Shelf()}
        self._mu_at = OWN
        self._mu_open: tuple[str, str] | None = None
        self._mu_parents: list[tuple[tuple[str, str] | None, str, str, int | None]] = []
        #: Where each section's list was, per library: (its card's key, scroll;
        #: None: the card alone is shown again).
        self._mu_spots: dict[tuple[str, str], tuple[str, int | None]] = {}
        #: Now playing's way in, waiting for its library (path, queue_at, since).
        self._mu_jump_wait: tuple[str, int | None, float] | None = None
        self._mu_scan: music.Scan | None = None
        self._mu_head_words = ""
        # The songs a walk did not find, remembered a while (core/music.py's
        # away_after); None until a walk has read them from the cache.
        self._mu_away: music.Away | None = None
        self._mu_walked = 0.0
        self._mu_walked_roots: tuple[str, ...] | None = None
        self._mu_loaded = False
        self._mu_loading = False
        self._mu_gen = 0

    def _mu_ready(self) -> None:
        if "_mu_gen" not in self.__dict__:
            self._mu_init()

    def _mu_profile_changed(self) -> None:
        """A profile may have queued songs without ever opening Music."""
        self.queue_clear()
        if "_mu_gen" not in self.__dict__:
            return
        self._mu_who_reset()
        self._mu_jump_wait = self._mu_open = None
        self._mu_parents.clear()
        self._mu_spots.clear()
        page = self._mu_page
        if page is not None and not sip.isdeleted(page):
            page.queue.set_items([])
            # The next profile's refresh renders its own lists.
            blocked = page.filter.blockSignals(True)
            page.filter.clear()
            page.filter.blockSignals(blocked)

    def _mu_restyle(self) -> None:
        """A new theme (mw_settings' _apply_theme_now) or language: the page
        - its rows, the queue and the covers' ground - in the new colours,
        its words again, and the cards dressed anew (their place and the
        choice kept)."""
        page = self._mu_page
        if page is None or sip.isdeleted(page):
            return
        page.restyle()
        page.retranslate()
        page.view.redress()

    def _mu_showing(self) -> bool:
        page, stack = self._mu_page, getattr(self, "_mid_stack", None)
        return (page is not None and stack is not None and not sip.isdeleted(page)
                and stack.currentWidget() is page)

    def _ensure_mu_page(self) -> MusicPlace:
        page = self._mu_page
        if page is not None and not sip.isdeleted(page):
            return page
        loader = getattr(self, "poster_art", None) or getattr(self, "logos", None)
        page = MusicPlace(loader)
        self._mu_page = page
        v = page.view
        v.dress_fn = self._mu_dress
        v.stars_on = self._mu_has_stars
        v.activated.connect(self._mu_activate)
        v.star.connect(self._mu_toggle_star)
        v.menu.connect(self._mu_menu)
        page.stations.strip.click_plays = None
        page.stations.activated.connect(self._mu_station_play)
        page.stations.menu.connect(self._mu_station_menu)
        page.back_requested.connect(self._mu_back)
        page.note_action.connect(self._mu_note_action)
        page.filter.textChanged.connect(lambda _t: self._mu_render())
        page.header.view_changed.connect(self._mu_section_picked)
        page.header.sort_changed.connect(self._mu_sort)
        page.new_list.clicked.connect(lambda: self._mu_name_list())
        page.queue_bar.save_btn.clicked.connect(self._mu_save_queue)
        self._mu_list_timer = QTimer(page)
        self._mu_list_timer.timeout.connect(self._mu_reload_lists)
        self._mu_list_timer.setInterval(2000)
        self._mu_count_timer = QTimer(page)
        self._mu_count_timer.setInterval(COUNT_MS)
        self._mu_count_timer.timeout.connect(self._mu_count_walk)
        page.layout_changed.connect(self._mu_layout_picked)
        page.head.play.connect(lambda: self._mu_play_open(False))
        page.head.shuffle.connect(lambda: self._mu_play_open(True))
        page.queue_activated.connect(self._mu_queue_play)
        page.queue.menu.connect(self._mu_queue_menu)
        page.queue_moved.connect(self._mu_queue_move)
        page.queue_nudged.connect(self._mu_queue_nudge)
        page.queue_removed.connect(self._mu_queue_remove)
        page.queue_clear.connect(self._mu_queue_clear)
        adopt = getattr(self, "_place_look_adopt", None)
        if callable(adopt):
            adopt(page)
        page.stations.set_hide_key("music_stations")
        page.stations.hide_requested.connect(self._place_row_hide)
        self._mid_stack.addWidget(page)
        return page

    def _place_music_show(self) -> bool:
        """Music in the middle pane (core/places: the place's own page):
        mw_places' hook for its entry and for Back from a page over it. False
        in TV mode, which holds the window."""
        if getattr(self, "_tv_on", False):
            return False
        self._mu_ready()
        if getattr(self, "_player_fs", False):
            self._exit_player_fullscreen()
        if getattr(self, "_focus_mode", False):
            self._set_focus_mode(False)
        self._pages_give_way()
        page = self._ensure_mu_page()
        self._mid_stack.setCurrentWidget(page)
        self._place_entered("music")
        self._mu_srv_picked = False
        self._mu_render()
        self._mu_look()
        self._mu_srv_look()
        (page.queue if self._mu_section() == "queue" else page.view).setFocus(
            Qt.FocusReason.OtherFocusReason)
        return True

    def _place_music_refresh(self) -> None:
        """A profile or a sync changed what it may show."""
        if self._mu_page is not None and not sip.isdeleted(self._mu_page):
            self._mu_render()
            self._mu_srv_look()

    def _place_look_music_rows(self) -> None:
        if self._mu_showing():
            self._mu_render_stations()

    def _close_music_page(self) -> None:
        if self._mu_showing():
            self._mid_stack.setCurrentIndex(0)

    def _mu_side_pick(self, item) -> None:
        """A direct shortcut always goes back to the playlist collection."""
        if not self._mu_showing() or self._profile_kids():
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        if name == WHO_ROW:
            self._mu_side_lists.setCurrentRow(-1)
            self._mu_who_choose()           # nobody is chosen on the server yet
            return
        if self._mu_open == ("list", name) or (name and name not in self._mu_lists()):
            return
        self._mu_spot_keep()
        self.settings.setValue(SECTION_KEY, "lists")
        self._mu_parents.clear()
        self._mu_open = None
        self._mu_page.filter.clear()
        self._mu_enter("list", name)

    def _mu_section(self) -> str:
        v = str(self.settings.value(SECTION_KEY, "albums") or "albums")
        if v == "lists" and not self._mu_lists_offered():
            return "albums"                 # a server that keeps no playlists
        return v if v in SECTIONS else "albums"

    def _mu_layout(self) -> str:
        v = str(self.settings.value(VIEW_KEY, "square") or "square")
        return v if v in ("square", "list") else "square"

    def _mu_section_picked(self, key: str) -> None:
        """A section's tab: its list where it was left (`_mu_spots`). The tab
        of the section an album, an artist or a playlist was opened from is
        Back to that list."""
        if key not in SECTIONS:
            return
        self._mu_srv_picked = True          # the library shown is the one meant
        self._mu_jump_wait = None
        if key == self._mu_section() and self._mu_open is not None and self._mu_parents:
            del self._mu_parents[1:]
            self._mu_back()
            return
        self._mu_spot_keep()
        self.settings.setValue(SECTION_KEY, key)
        self._mu_parents.clear()
        self._mu_open = None
        self._mu_render()
        self._mu_spot_back()

    # -- where each list was ------------------------------------------------------------------
    def _mu_view_key(self, view) -> str:
        """The key of the card the keys are on in *view* ("" none)."""
        try:
            idx = view.currentIndex()
            items = view.items()
            if idx.isValid() and 0 <= idx.row() < len(items):
                return str(getattr(items[idx.row()], "key", "") or "")
        except Exception:
            pass
        return ""

    def _mu_spot_keep(self) -> None:
        """Where the section's own list is, kept for its tab and library: as
        it shows, or - inside what was opened from it - where it was then."""
        page = self._mu_page
        if page is None or sip.isdeleted(page) or page.area is None:
            return
        section = self._mu_section()
        if self._mu_open is None:
            view = page.queue if section == "queue" else page.view
            spot = (self._mu_view_key(view), page.area.verticalScrollBar().value())
        elif self._mu_parents and self._mu_parents[0][0] is None:
            _opened, _words, key, top = self._mu_parents[0]
            spot = (key, top)
        else:
            return
        self._mu_spots[(self._mu_at, section)] = spot

    def _mu_spot_back(self) -> None:
        """The section's list shown where it was left, else from its top."""
        page = self._mu_page
        if page is None or sip.isdeleted(page) or page.area is None:
            return
        key, top = self._mu_spots.get((self._mu_at, self._mu_section()), ("", 0))
        if key or top is None or top:
            self._mu_focus(key, top)
        else:
            page.area.verticalScrollBar().setValue(0)

    def _mu_layout_picked(self, layout: str) -> None:
        if layout in ("square", "list"):
            self.settings.setValue(VIEW_KEY, layout)
            self._mu_render()

    def _mu_focus(self, key: str, top: int | None = None) -> None:
        """Restore a row after the list or grid has its new geometry - and
        the place it was scrolled to (*top*) once the page is that tall."""
        page, opened, section = self._mu_page, self._mu_open, self._mu_section()
        profile = getattr(self, "_profile_gen", 0)

        def still() -> bool:
            return not (page is None or sip.isdeleted(self) or sip.isdeleted(page)
                        or profile != getattr(self, "_profile_gen", 0)
                        or not self._mu_showing() or self._mu_page is not page
                        or opened != self._mu_open or section != self._mu_section())

        def reveal() -> None:
            if not still():
                return
            view = page.queue if section == "queue" else page.view
            view.doItemsLayout()
            page.body.layout().activate()
            if key:
                view.focus_key(key)
            if top is not None and page.area is not None:
                bar = page.area.verticalScrollBar()
                bar.setValue(top)
                if bar.value() < top:
                    self._mu_scroll_when(bar, top, still)
        QTimer.singleShot(0, reveal)

    @staticmethod
    def _mu_scroll_when(bar, top: int, still) -> None:
        """The page scrolled to *top* once it is that tall: the scroll area
        takes the list's new height a moment after its cards (a long list of
        the server's came back to its top). Waited for `TOP_WAIT_MS` at most,
        never over a scroll the person made meanwhile, nor once *still*() is
        False (another list shows)."""
        at = [bar.value()]

        def done() -> None:
            try:
                bar.rangeChanged.disconnect(grew)
            except (TypeError, RuntimeError):
                pass

        def grew(_low: int, high: int) -> None:
            if not still() or bar.value() != at[0]:
                done()
                return
            bar.setValue(min(top, high))
            at[0] = bar.value()
            if high >= top:
                done()
        bar.rangeChanged.connect(grew)
        QTimer.singleShot(TOP_WAIT_MS, done)

    def _mu_enter(self, kind: str, key: str) -> None:
        page = self._mu_page
        if page is None:
            return
        self._mu_jump_wait = None
        top = page.area.verticalScrollBar().value() if page.area is not None else 0
        self._mu_parents.append((self._mu_open, page.filter.text(), f"{kind}:{key}", top))
        self._mu_open = (kind, key)
        if page.filter.text():
            page.filter.clear()  # textChanged renders the new page
        else:
            self._mu_render()
        page.scroll_to_top()

    def _mu_back(self) -> None:
        page = self._mu_page
        if self._mu_open is None or page is None:
            return
        self._mu_jump_wait = None
        self._mu_open, words, focus, top = self._mu_parents.pop() if self._mu_parents else (None, "", "", 0)
        if page.filter.text() != words:
            page.filter.setText(words)
        else:
            self._mu_render()
        self._mu_focus(focus, top)

    def _mu_jump(self, path: str, queue_at: int | None = None, waited: bool = False) -> None:
        """A song started in Music belongs to its album - or Songs, or the
        playlist open - in the library it is of; the queue only for a song no
        album holds. *queue_at*: its row in the window's queue where that is
        not the player's (the music beside a video, mw_side_music; -1 none).
        A library still being read is waited for (`_mu_jump_wait`)."""
        self._show_place("music")
        self._mu_library_for(path)
        page, lib = self._mu_page, self._mu_lib
        if page is None or not self._mu_showing():
            return
        section = self._mu_section()
        album = lib.album_of.get(path) if lib else None
        if album is None and not waited and self._mu_reading(path):
            self._mu_jump_wait = (path, queue_at, time.monotonic())
            return
        if album is None:
            if section != "queue" or self._mu_open is not None:
                self._mu_section_picked("queue")
            at = getattr(self, "_track_index", -1) if queue_at is None else queue_at
            self._mu_focus(f"q{at}")
            return
        # Where a list was is known only while it was the one shown: a level
        # opened here after a section or a level left on the way says no
        # scroll, and Back to it shows the card it was opened from.
        depth, moved = len(self._mu_parents), False
        if section == "queue":
            self._mu_section_picked("albums")
            section, moved = "albums", True
        if section == "lists" and self._mu_open and self._mu_open[0] == "list" and any(
                t.path == path for t in self._mu_open_tracks()):
            key = "song:" + path
        elif section == "songs":
            key = "song:" + path
        else:
            if section == "lists":
                self._mu_section_picked("albums")
                moved = True
            if self._mu_open != ("album", album.key):
                if self._mu_open is not None and self._mu_open[0] == "album":
                    self._mu_back()
                    moved = True
                if section == "artists" and lib:
                    artist = next((a for a in lib.artists if album in a.albums), None)
                    if artist and self._mu_open != ("artist", artist.key):
                        if self._mu_open is not None:
                            self._mu_back()
                            moved = True
                        depth = min(depth, len(self._mu_parents))
                        self._mu_enter("artist", artist.key)
                depth = min(depth, len(self._mu_parents))
                self._mu_enter("album", album.key)
            if moved:
                self._mu_parents[depth:] = [(o, w, f, None)
                                            for o, w, f, _t in self._mu_parents[depth:]]
            key = "track:" + path
        if page.view.row_of(key) < 0:
            page.filter.clear()
        self._mu_focus(key)

    def _mu_reading(self, path: str) -> bool:
        """The library *path*'s song is of still being read: this computer's
        index from before or its walk, the paired server's catalogue."""
        if server_song(path):
            if self._mu_srv_paired() is None:
                return False
            shelf = self.__dict__.get("_mu_shelves", {}).get(SERVER)
            return (shelf is None or shelf.lib is None
                    or bool(getattr(self, "_mu_srv_loading", False)))
        return bool(self._mu_loading or not self._mu_loaded
                    or (self._mu_scan is not None and not self._mu_scan.done))

    def _mu_jump_settle(self) -> None:
        """(_mu_render) Now playing's way in, waiting for its library: taken
        once the library is read - while Music still shows, not too late."""
        wait = self.__dict__.get("_mu_jump_wait")
        if wait is None:
            return
        path, queue_at, since = wait
        if not self._mu_showing() or time.monotonic() - since > JUMP_WAIT_S:
            self._mu_jump_wait = None
            return
        if self._mu_reading(path):
            return
        self._mu_jump_wait = None
        self._mu_jump(path, queue_at, waited=True)

    def _mu_player_action(self, action: str, offset: int) -> None:
        """Only act on the currently playing Music row, even after browsing away."""
        lp = getattr(self, "_last_playback", None) or {}
        url = lp.get("url")
        if (not url or self._profile_kids() or lp.get("kind") != "local"
                or not (lp.get("item") or {}).get("_music") or self.player.current_url != url):
            return
        # A file's path, or a server song's name: what the place knows it by.
        path = str((lp.get("item") or {}).get("_path") or url)
        if action in ("star", "add") and server_song(path) and offset < 0 and not (
                self._mu_stars_kept() if action == "star" else self._mu_who_on()):
            return                  # the server's: its viewer's, with one chosen
        if action == "star":
            if offset < 0:
                self._mu_toggle_star(path)
            else:
                i = self._track_index + 1 + offset
                # A server song to come shows the server's mark, never a star.
                if 0 <= i < len(self._track_queue) and not self._track_queue[i].get("_srv_song"):
                    self._mu_toggle_star(self._track_queue[i].get("_path", ""))
            return
        if action == "play":
            index = getattr(self, "_track_index", -1) + 1 + offset
            if offset >= 0:
                with self._from_pane():
                    self._play_queued(index)
            return
        if action == "queue":
            self.open_queue()
            return
        shelf = self._mu_shelf_of(path)
        lib = shelf.lib if shelf is not None else None
        album = lib.album_of.get(path) if lib else None
        if album is None or lib is None:
            return
        if action == "artist":
            self._exit_popout_if_active()
            self._show_place("music")
            self._mu_library_for(path)
            self._mu_section_picked("artists")
            person = next((p for p in lib.artists if album in p.albums), None)
            if person is not None:
                self._mu_enter("artist", person.key)
        if action == "add":
            from PyQt6.QtGui import QCursor
            menu = QMenu(self)
            self._mu_list_choices(menu, [t for t in album.tracks if t.path == path])
            menu.exec(QCursor.pos())

    def open_queue(self) -> None:
        """The queue: Music's own section (the queue window it replaces)."""
        self._mu_ready()
        self.settings.setValue(SECTION_KEY, "queue")
        self._mu_parents.clear()
        self._mu_open = None
        self._show_place("music")

    # -- the index --------------------------------------------------------------------------------

    def _mu_index_path(self) -> str:
        return str(default_image_cache_dir("meta") / "music_index.json")

    def _mu_away_path(self) -> str:
        return str(default_image_cache_dir("meta") / "music_away.json")

    def _mu_roots(self) -> list[str]:
        """The folders the person added to Local files: what is walked."""
        dirs = getattr(self, "_local_dirs", None)
        # A network mount can take a long time to answer. Scan opens each
        # directory on its worker and already handles a missing one.
        return [os.path.normpath(d) for d in (dirs() if callable(dirs) else []) if d]

    def _mu_look(self) -> None:
        """The index from before at once, the first time; then the folders
        walked again when it is time."""
        if self._mu_loading:
            return
        if not self._mu_loaded:
            self._mu_loading = True
            path, gen = self._mu_index_path(), self._mu_gen

            def done(got) -> None:
                self._mu_loading = False
                self._mu_loaded = True
                if gen == self._mu_gen and not self._mu_shelf(OWN).tracks:
                    self._mu_take(got)
                self._mu_walk()

            run_async(self.pool, lambda: Sorted(*music.load(path)), done,
                      lambda _e: done(Sorted([], {})))
            return
        if (tuple(self._mu_roots()) != self._mu_walked_roots
                or time.monotonic() - self._mu_walked > RESCAN_S):
            self._mu_walk()

    def _mu_walk(self) -> None:
        """Local files' folders walked for music on the pool, a slice at a
        time; one walk at a time."""
        # A second visit or Add folder while the index is still loading
        # must not start a walk without it. The callback reads today's roots.
        if self._mu_loading:
            return
        roots = self._mu_roots()
        changed = tuple(roots) != self._mu_walked_roots
        if self._mu_scan is not None and not self._mu_scan.done:
            if not changed:
                return
            self._mu_scan.cancel()
        self._mu_walked_roots = tuple(roots)
        own = self._mu_shelf(OWN)           # whichever library is shown
        self._mu_walked = time.monotonic()
        pruned = False
        if changed and own.tracks:
            # Hide removed folders immediately, including in an index
            # loaded from disk. Keep their tags for a later re-add.
            prefixes = tuple(os.path.normcase(d).rstrip(os.sep) + os.sep for d in roots)
            kept = [t for t in own.tracks if os.path.normcase(t.path).startswith(prefixes)]
            if len(kept) != len(own.tracks):
                self._mu_remember(own.tracks, kept)
                albums = {music.album_folder(t.path) for t in kept}
                self._mu_take(Sorted(kept, {k: v for k, v in own.covers.items() if k in albums}))
                pruned = True
        if not roots:
            self._mu_scan = None
            if pruned:
                self._mu_save()
            self._mu_render()
            return
        scan = self._mu_scan = music.Scan(roots, known=own.tracks)
        self._mu_render()
        away, away_path, today = self._mu_away, self._mu_away_path(), _today()
        shown, shown_covers = own.tracks, own.covers
        scan.showing(shown, shown_covers)
        wait, had = PART_S, 0

        def part():
            """On until the walk ends, or has read new songs for a while."""
            until = time.monotonic() + wait
            while not scan.step(SLICE_S):
                if scan.read > had and time.monotonic() >= until:
                    return Sorted(*scan.so_far())
            return None

        def work():
            # A share that was away, back: its songs are known from before.
            read = music.load_away(away_path, today) if away is None else None
            scan.remember(t for t, _day in (read if away is None else away).values())
            return go_on(read)

        def go_on(read=None):
            some = part()
            if some is not None:
                return scan, read, some
            changed = not scan.cancelled and (
                {(t.path, t.size, t.mtime) for t in scan.tracks}
                != {(t.path, t.size, t.mtime) for t in shown}
                or scan.covers != shown_covers)
            return scan, read, Sorted(scan.tracks, scan.covers) if changed else None

        def done(got) -> None:
            nonlocal shown, shown_covers, wait, had
            s, read, fresh = got
            if read is not None and self._mu_away is None:
                self._mu_away = read
            if s is not self._mu_scan or s.cancelled:
                return
            if roots != self._mu_roots():
                self._mu_walk()          # the folders changed during this walk
                return
            if not s.done:
                shown, shown_covers = fresh.tracks, fresh.covers
                wait, had = min(wait * 2, PART_MAX_S), s.read
                self._mu_take(fresh)
                self._mu_save()
                run_async(self.pool, go_on, done, failed)
                return
            if s.cut:
                log.info("music: the walk stopped at its limit (%d tracks, %d folders)",
                         len(s.tracks), s.dirs)
            log.info("music: %d tracks in %d folders (%d read)", len(s.tracks), s.dirs, s.read)
            if fresh is not None:
                self._mu_remember(self._mu_shelf(OWN).tracks, s.tracks)
                self._mu_take(fresh)
            if fresh is not None or pruned:
                self._mu_save()
            self._mu_render()

        def failed(e) -> None:
            if scan is not self._mu_scan or scan.cancelled:
                return
            self._mu_scan = None
            self._mu_walked = float("-inf")
            log.warning("music: the folders were not walked: %s", e)
            self._mu_render()

        run_async(self.pool, work, done, failed)

    def _mu_remember(self, before, found) -> None:
        """The songs the index held *before* a walk that it did not find -
        a share not connected this time, a folder taken out of Local files
        - remembered a while beside the index (core/music.py's away_after):
        back with the size and modified time they had, they are not read
        again, however many they are. Never shown: only what a walk found
        is in the place."""
        before, found = list(before), list(found)
        path, today = self._mu_away_path(), _today()
        if self._mu_away is None:           # no walk has read them yet
            def read(got) -> None:
                if self._mu_away is None:
                    self._mu_away = got
                self._mu_remember(before, found)

            run_async(self.pool, lambda: music.load_away(path, today), read,
                      lambda _e: read({}))
            return
        away = music.away_after(before, self._mu_away, found, today)
        if away != self._mu_away:
            self._mu_away = away
            log.info("music: %d songs that are away remembered", len(away))
            run_async(self.pool, lambda: music.save_away(path, away), lambda _r: None,
                      lambda e: log.debug("music: the songs away were not kept: %s", e))

    def _mu_take(self, got: Sorted, at: str = OWN) -> None:
        """The songs of the library *at* (this computer's by default) as a
        walk or the server gave them, sorted out where they were read."""
        shelf = self._mu_shelf(at)
        for part in Sorted.__slots__:
            setattr(shelf, part, getattr(got, part))
        if at == OWN:
            self._mu_gen += 1
        if at == self._mu_at and self._mu_open is not None:
            kind, key = self._mu_open
            gone = (bool(key) and key not in self._mu_lists() if kind == "list" else
                    key not in self._mu_lib.by_key if kind == "album"
                    else key not in self._mu_lib.artist_by_key)
            if gone:
                self._mu_open = None
                self._mu_parents.clear()
        self._mu_render()

    def _mu_save(self) -> None:
        own = self._mu_shelf(OWN)
        path, tracks, covers = self._mu_index_path(), list(own.tracks), dict(own.covers)
        run_async(self.pool, lambda: music.save(path, tracks, covers), lambda _r: None,
                  lambda e: log.debug("music: the index was not kept: %s", e))

    def _mu_shutdown(self) -> None:
        getattr(self, "_local_cancel_queue", lambda: None)()
        scan = getattr(self, "_mu_scan", None)
        if scan is not None:
            scan.cancel()

    # -- what it shows ----------------------------------------------------------------------------

    def _mu_cover(self, album: music.Album) -> str:
        if album.cover:
            return album.cover
        picture = self._mu_inner.get(album.key, "")
        if not picture and self._mu_at == SERVER:
            picture = self._mu_srv_cover_kept(album, self._mu_shelf_now())
        if picture.startswith("https://") and self.settings.value("music_art_online", "true") != "true":
            return ""
        return picture

    def _mu_artist_name(self, name: str) -> str:
        if name == music.VARIOUS:
            return tr("music_various")
        return name or tr("music_unknown_artist")

    def _mu_cards(self) -> tuple[list[PlaceCard], str, str]:
        """The cards, the header's title and its count."""
        lib = self._mu_lib
        page = self._mu_page
        words = page.filter.text().strip() if page is not None else ""
        if self._mu_scope() == "lists":
            return self._mu_list_cards(words), tr("menu_playlists"), ""
        if lib is None:
            return [], tr("nav_music"), ""
        order = self._mu_order()
        if self._mu_open is not None:
            kind, key = self._mu_open
            if kind == "list":
                tracks = self._mu_list_tracks(key)
                return ([self._mu_song_card(t, True) for t in tracks
                         if words.casefold() in " ".join((t.title, t.artist, t.album)).casefold()],
                        key or tr("music_favorite_songs"), count("music_count_songs", len(tracks)))
            if kind == "album" and key in lib.by_key:
                return self._mu_album_cards(lib.by_key[key], words)
            if kind == "artist" and key in lib.artist_by_key:
                person = lib.artist_by_key[key]
                matches = {a.key for a in lib.matching(words)[1]} if words else None
                albums = ordered([a for a in person.albums if matches is None or a.key in matches],
                                 order)
                return ([self._mu_album_card(a, with_artist=person.name == music.VARIOUS)
                         for a in albums], self._mu_artist_name(person.name),
                        count("music_count_albums", len(person.albums)))
        artists, albums, songs = lib.matching(words)
        section = self._mu_section()
        if section == "artists":
            return ([self._mu_artist_card(p) for p in ordered(artists, order)], tr("nav_music"),
                    count("music_count_artists", len(artists)))
        if section == "songs":
            return ([self._mu_song_card(t, True) for t in ordered(songs, order)], tr("nav_music"),
                    count("music_count_songs", len(songs)))
        return ([self._mu_album_card(a) for a in ordered(albums, order)], tr("nav_music"),
                count("music_count_albums", len(albums)))

    def _mu_album_card(self, a: music.Album, with_artist: bool = True) -> PlaceCard:
        line = line_of([self._mu_artist_name(a.artist) if with_artist else "", a.year])
        return PlaceCard(key="album:" + a.key, title=a.title, line=line,
                         image=self._mu_cover(a), data=("album", a))

    def _mu_artist_card(self, p: music.Artist) -> PlaceCard:
        cover = next((self._mu_cover(a) for a in reversed(p.albums) if self._mu_cover(a)), "")
        return PlaceCard(key="artist:" + p.key, title=self._mu_artist_name(p.name),
                         line=count("music_count_albums", len(p.albums)), image=cover,
                         data=("artist", p))

    def _mu_song_card(self, t: music.Track, whole: bool) -> PlaceCard:
        lib = self._mu_lib
        album = lib.album_of.get(t.path) if lib is not None else None
        cover = self._mu_cover(album) if album is not None else ""
        if whole:
            line = line_of([t.artist or t.albumartist, t.album, length_text(t.length)])
        else:
            other = t.artist and album is not None and t.artist != album.artist
            line = line_of([t.artist if other else "", length_text(t.length)])
        if not whole:
            # A compact track number beside the title on the album page.
            return PlaceCard(key="track:" + t.path, title=t.title, line=line,
                             initials=str(t.track) if t.track else "·", data=("song", t))
        return PlaceCard(key="song:" + t.path, title=t.title, line=line, image=cover,
                         data=("song", t))

    def _mu_album_cards(self, a: music.Album, words: str) -> tuple[list[PlaceCard], str, str]:
        cards: list[PlaceCard] = []
        terms = words.lower()
        discs = a.discs > 1
        disc = None
        for t in a.tracks:
            if terms and terms not in t.title.lower() and terms not in t.artist.lower():
                continue
            if discs and (t.disc or 1) != disc:
                disc = t.disc or 1
                cards.append(PlaceCard(key=f"disc:{disc}", title=tr("music_disc", n=disc),
                                       heading=True))
            cards.append(self._mu_song_card(t, False))
        return cards, a.title, count("music_count_songs", len(a.tracks))

    def _mu_render(self) -> None:
        page = self._mu_page
        if page is None or sip.isdeleted(page):
            return
        if self._mu_at == SERVER and self._mu_srv_paired() is None:
            self._mu_srv_gone()     # no longer to be had (a kids profile, unpaired)
            return
        try:
            section = self._mu_section()
            if self._mu_showing():
                self._mu_list_timer.start()
                self._mu_side_refresh()
            queue = section == "queue" and self._mu_open is None
            page.set_sections(section, lists=self._mu_lists_offered())
            self._mu_tools(page)
            page.show_queue(queue)
            if queue:
                self._mu_render_queue()
            else:
                self._mu_render_cards()
            self._mu_render_stations()
            self._mu_mark_playing()
        except Exception:
            log.exception("music: the place was not drawn")
        self._mu_jump_settle()

    def _mu_render_cards(self) -> None:
        page = self._mu_page
        assert page is not None
        cards, title, count = self._mu_cards()
        opened = self._mu_open
        album = opened is not None and opened[0] in ("album", "list")
        layout = "list" if album or (opened is None and self._mu_section() == "songs") \
            else self._mu_layout()
        page.set_layout(layout, "square")
        page.view.set_favorites(self._mu_stars())
        page.view.set_items(cards)
        page.header.set_title(title)
        self._mu_head_words = self._mu_srv_header(page, count)
        reading = self._mu_walk_line()
        page.header.set_count(line_of([self._mu_head_words, reading]))
        back = {"albums": "music_back_albums", "artists": "music_back_artists",
                "lists": "menu_playlists",
                "songs": "music_back_songs"}.get(self._mu_section(), "music_back_albums")
        parent = self._mu_parents[-1][0] if self._mu_parents else None
        artist = self._mu_lib.artist_by_key.get(parent[1]) if parent and self._mu_lib else None
        page.set_back(tr("fp_back_to", name=self._mu_artist_name(artist.name)) if artist else
                      tr(back) if opened is not None else None)
        page.set_switch_off(opened is not None)
        page.show_layout_switch(not album and not (opened is None
                                                   and self._mu_section() == "songs"),
                                self._mu_layout())
        self._mu_render_head()
        self._mu_count_timer.stop()
        page.set_note_kind("folder")
        if reading:
            self._mu_count_timer.start()
        if cards:
            page.set_note("")
        elif self._mu_who_note(page):
            pass                            # the server's playlists: its viewer's
        elif self._mu_srv_note(page):
            pass                            # the server's library: its own words
        elif opened == ("list", "") and not page.filter.text().strip():
            page.set_note(tr("music_star_hint"))
        elif self._mu_scope() in ("lists", "list"):
            page.set_note(tr("music_no_match" if page.filter.text().strip() else "music_list_hint"))
        elif not self._mu_roots():
            page.set_note(tr("music_no_folder"), action=True)
        elif self._mu_scan is not None and not self._mu_scan.done and not self._mu_tracks:
            page.set_note(walk_words(self._mu_scan))
            self._mu_count_timer.start()
        elif self._mu_tracks and page.filter.text().strip():
            page.set_note(tr("music_no_match"))
        else:
            page.set_note(tr("music_none"))

    def _mu_count_walk(self) -> None:
        """The first walk's words with how far it has come, each second: a
        large share takes minutes, and words that stand still look stuck.
        The words alone, only where they stand; whatever else is shown
        since drew the place, which stopped this."""
        page, scan = self._mu_page, self._mu_scan
        if page is None or sip.isdeleted(page) or scan is None or scan.done:
            self._mu_count_timer.stop()
        elif page.isVisible():
            reading = self._mu_walk_line()
            if reading:
                page.header.set_count(line_of([self._mu_head_words, reading]))
            elif not self._mu_tracks:
                page.set_note(walk_words(scan))

    def _mu_walk_line(self) -> str:
        """How far the reading under way has come, beside the count while
        the first songs already show - as Local files' library says it.
        Nothing of a walk that finds only what is known."""
        scan = self._mu_scan
        if (self._mu_at != OWN or scan is None or scan.done or not scan.read
                or not self._mu_tracks):
            return ""
        return tr("local_scanning_n", files=len(scan.tracks), folders=scan.dirs)

    def _mu_render_head(self) -> None:
        page = self._mu_page
        assert page is not None
        lib, opened = self._mu_lib, self._mu_open
        if lib is None or opened is None:
            page.head.hide()
            return
        kind, key = opened
        if kind == "list":
            tracks = self._mu_list_tracks(key)
            page.head.show_for(tr("menu_playlists"), key or tr("music_favorite_songs"),
                               line_of([count("music_count_songs", len(tracks)),
                                        total_text(sum(t.length or 0 for t in tracks))]))
            if tracks:
                first = lib.album_of[tracks[0].path]
                self._mu_head_cover(self._mu_cover(first), first)
            page.head.play_btn.setEnabled(bool(tracks))
            page.head.shuffle_btn.setEnabled(bool(tracks))
        elif kind == "album" and key in lib.by_key:
            a = lib.by_key[key]
            meta = line_of([self._mu_artist_name(a.artist), a.year,
                            count("music_count_songs", len(a.tracks)), total_text(a.length)])
            page.head.show_for(tr("music_album"), a.title, meta)
            self._mu_head_cover(self._mu_cover(a), a)
        elif kind == "artist" and key in lib.artist_by_key:
            p = lib.artist_by_key[key]
            meta = line_of([count("music_count_albums", len(p.albums)),
                            count("music_count_songs", p.tracks)])
            page.head.show_for(tr("music_artist"), self._mu_artist_name(p.name), meta,
                               tr("music_play_all"))
            cover = next((self._mu_cover(a) for a in reversed(p.albums) if self._mu_cover(a)), "")
            self._mu_head_cover(cover, p.albums[-1] if p.albums else None)
        else:
            page.head.hide()
            return
        if kind != "list":
            page.head.play_btn.setEnabled(True)
            page.head.shuffle_btn.setEnabled(True)
        page.head.show()

    def _mu_head_cover(self, cover: str, album: music.Album | None) -> None:
        page = self._mu_page
        if page is None:
            return
        if not cover:
            if album is not None:
                self._mu_ask_inner(album)
            return
        loader = getattr(self, "poster_art", None) or getattr(self, "logos", None)
        if loader is None:
            return
        opened = self._mu_open

        def got(pm: QPixmap | None) -> None:
            if (pm is not None and not pm.isNull() and self._mu_open == opened
                    and self._mu_page is not None and not sip.isdeleted(self._mu_page)):
                self._mu_page.head.set_cover(pm)
        try:
            hit = loader.cache.get(cover) if hasattr(loader, "cache") else None
            if hit is not None and not hit.isNull():
                got(hit)
            else:
                loader.get(cover, got)
        except Exception as e:
            log.debug("music: no cover: %s", e)

    def _mu_dress(self, card) -> None:
        """A card as it paints: an album's cover from its files when its
        folder has none, asked once."""
        data = getattr(card, "data", None)
        if not isinstance(data, tuple) or card.image or card.key.startswith("track:"):
            return
        album = self._mu_album_for(data)
        if album is not None:
            self._mu_ask_inner(album)

    def _mu_album_for(self, data) -> music.Album | None:
        kind, thing = data
        if kind == "list":
            return None
        if kind == "album":
            return thing
        if kind == "artist":
            return thing.albums[-1] if thing.albums else None
        lib = self._mu_lib
        return lib.album_of.get(thing.path) if lib is not None else None

    def _mu_ask_inner(self, album: music.Album) -> None:
        key = album.key
        shelf = self._mu_shelf_now()        # the one asked for: the answer is its own
        if key in shelf.inner or key in shelf.asked or not album.tracks:
            return
        if server_song(album.tracks[0].path):
            # The server's: its cover from the server, nothing read here.
            self._mu_srv_cover(album, shelf)
            return
        if shelf.retry.get(key, 0) > time.monotonic():
            return
        embedded = getattr(self, "_embedded_cover", None)
        if not callable(embedded):
            return
        shelf.asked.add(key)
        first = album.tracks[0].path
        online = self.settings.value("music_art_online", "true") == "true"

        def find_cover() -> str:
            from ..core import audiotags
            from ..providers import album_art
            cover = embedded(first)
            if cover or not online:
                return cover or ""
            return album_art.lookup(first, audiotags.probe(first).tags)

        def done(path) -> None:
            shelf.asked.discard(key)
            if path and path.startswith("https://"):
                from ..providers import album_art
                if self.settings.value("music_art_online", "true") != "true" or not album_art.allowed(first):
                    return
            if path:
                shelf.retry.pop(key, None)
                shelf.inner[key] = path
                self._mu_inner_came(key, path, shelf)
            else:
                shelf.retry[key] = time.monotonic() + 60

        run_async(self.pool, find_cover, done, lambda _e: done(""))

    def _mu_inner_came(self, key: str, path: str, shelf: Shelf | None = None) -> None:
        """An album's cover found in its files (or come from the server):
        on its cards and its head, nothing laid out again - only while the
        library it is of (*shelf*) is the one shown."""
        page = self._mu_page
        if page is None or sip.isdeleted(page):
            return
        if shelf is not None and shelf is not self._mu_shelf_now():
            return
        for c in page.view.items():
            d = getattr(c, "data", None)
            if isinstance(d, tuple) and not c.image and not c.key.startswith("track:"):
                album = self._mu_album_for(d)
                if album is not None and album.key == key:
                    c.image = path
        page.view.viewport().update()
        opened = self._mu_open
        if opened is not None and page.head.isVisible():
            album = None
            lib = self._mu_lib
            if lib is not None and opened[0] == "album":
                album = lib.by_key.get(opened[1])
            elif lib is not None and opened[0] == "artist" and opened[1] in lib.artist_by_key:
                albums = lib.artist_by_key[opened[1]].albums
                album = albums[-1] if albums else None
            if album is not None and album.key == key:
                self._mu_head_cover(path, None)

    def _mu_render_queue(self) -> None:
        page = self._mu_page
        assert page is not None
        q = list(getattr(self, "_track_queue", []) or [])
        cards = []
        total = 0.0
        for n, it in enumerate(q):
            path = str(it.get("_path") or "")
            away = server_song(path)
            t = self._mu_track_named(path)
            seconds = t.length if t is not None else it.get("_seconds") if away else None
            if seconds:
                total += seconds
            artist = str(it.get("_artist") or (t.artist if t else "") or "")
            length = length_text(seconds)
            cards.append(PlaceCard(key=f"q{n}", title=str(it.get("_title") or it.get("name")
                                                           or os.path.basename(path)),
                                   line=line_of([artist, length,
                                                 tr("hs_rec_where") if away else ""]),
                                   image=str(it.get("stream_icon") or ""), data=n))
        page.queue.set_items(cards)
        page.header.set_title(tr("music_queue"))
        page.header.set_count(count("music_count_songs", len(q)))
        page.set_libraries(False)           # the queue is both libraries':
        page.set_origin("", None)           # its own bar says how much it holds
        page.set_back(None)
        page.set_switch_off(False)
        page.show_layout_switch(False)
        page.queue_bar.words.setText(line_of([count("music_count_songs", len(q)),
                                              total_text(total) if total else ""]))
        page.queue_bar.clear_btn.setEnabled(bool(q))
        page.queue_bar.save_btn.setEnabled(bool(self._mu_queued_tracks()))
        page.set_note("" if q else tr("music_queue_empty"))

    def _mu_render_stations(self) -> None:
        page = self._mu_page
        if page is None or sip.isdeleted(page):
            return
        cards: list[PlaceCard] = []
        top = self._mu_open is None and not page.filter.text().strip()
        shown = getattr(self, "_place_row_shown", None)
        offline = getattr(self, "_offline", lambda: False)()
        rows = getattr(self, "_radio_fav_rows", None)
        if top and not offline and callable(rows) and (not callable(shown)
                                                       or shown("music_stations")):
            shut = getattr(self, "_fav_shut", lambda: ())
            try:
                favs = rows(exclude_groups=shut())
            except Exception:
                favs = []
            from .radio_place import station_line
            for it in favs:
                key = str(it.get("_key") or "")
                cards.append(PlaceCard(key=key, title=str(it.get("name") or ""),
                                       line=line_of([station_line(str(it.get("_sub") or ""))]),
                                       image=str(it.get("stream_icon") or ""), data=it,
                                       fit=True))
        page.stations.set_cards(cards)
        page.stations.setVisible(bool(cards))
        lp = getattr(self, "_last_playback", None) or {}
        page.stations.set_playing(lp.get("item", {}).get("_key") if lp.get("kind") == "radio"
                                  and isinstance(lp.get("item"), dict) else None)

    def _place_music_playing(self) -> None:
        """(the playback path) What plays marked, and the queue said again."""
        if not self._playing_key:
            self._np_layout()
        if self._mu_showing():
            if self._mu_section() == "queue" and self._mu_open is None:
                self._mu_render_queue()
            self._mu_render_stations()
            self._mu_mark_playing()

    def _mu_mark_playing(self) -> None:
        page = self._mu_page
        if page is None or sip.isdeleted(page):
            return
        lp = getattr(self, "_last_playback", None) or {}
        playing = getattr(getattr(self, "player", None), "current_url", None)
        url = lp.get("url") if playing and lp.get("kind") == "local" else None
        item = lp.get("item")
        if url and isinstance(item, dict) and item.get("_path"):
            url = item["_path"]             # a server song is known by its name
        beside = getattr(self, "_sm_song_path", lambda: None)()
        if beside:
            url = beside                    # the song beside a video (mw_side_music)
        key = None
        if url:
            for c in page.view.items():
                d = getattr(c, "data", None)
                if isinstance(d, tuple) and d[0] == "song" and d[1].path == url:
                    key = c.key
                    break
                if isinstance(d, tuple) and d[0] == "album" and any(
                        t.path == url for t in d[1].tracks):
                    key = c.key
                    break
        page.view.set_playing(key)
        i = getattr(self, "_track_index", -1)
        page.queue.set_playing(f"q{i}" if url and i >= 0 else None)

    # -- playing ----------------------------------------------------------------------------------

    def _mu_rows(self, tracks) -> list[dict]:
        out = []
        shown = self._mu_shelf_now()
        covers: dict[int, str] = {}         # an album's asked for once
        for t in tracks:
            shelf = self._mu_shelf_of(t.path)
            lib = shelf.lib if shelf is not None else None
            album = lib.album_of.get(t.path) if lib is not None else None
            cover = ""
            if album is not None:
                if id(album) not in covers:
                    covers[id(album)] = (self._mu_cover(album) if shelf is shown
                                         else album.cover or shelf.inner.get(album.key, ""))
                cover = covers[id(album)]
            out.append(track_row(t, cover, shelf.ids.get(t.path, "") if shelf is not None else ""))
        return out

    def _mu_play(self, tracks, start: int = 0) -> None:
        """*tracks* as the queue, from *start*: one's own music through the
        window's queue (mw_queue) - the first that is still there."""
        rows = self._mu_rows(tracks)
        if not rows:
            return
        with self._from_pane(), self._queue_asks():
            self._track_queue = rows
            self._track_index = -1
            self._queue_explicit = True
            for i in range(max(0, start), len(rows)):
                if self._play_queued(i):
                    break
        if self._mu_section() == "queue" and self._mu_open is None:
            self._mu_render()
        else:
            self._mu_mark_playing()         # the cards are the same: only what plays moved

    def _mu_open_tracks(self) -> list[music.Track]:
        lib, opened = self._mu_lib, self._mu_open
        if lib is None or opened is None:
            return []
        kind, key = opened
        if kind == "list":
            return self._mu_list_tracks(key)
        if kind == "album" and key in lib.by_key:
            return list(lib.by_key[key].tracks)
        if kind == "artist" and key in lib.artist_by_key:
            return [t for a in ordered(lib.artist_by_key[key].albums, self._mu_order())
                    for t in a.tracks]
        return []

    def _mu_play_open(self, shuffle: bool) -> None:
        tracks = self._mu_open_tracks()
        if shuffle:
            random.shuffle(tracks)
        self._mu_play(tracks)

    def _mu_activate(self, card) -> None:
        """A double click or Enter: an album or an artist opens, a song plays
        - an album's from it on, every song from it on."""
        data = getattr(card, "data", None)
        if not isinstance(data, tuple):
            return
        kind, thing = data
        if kind == "list":
            self._mu_enter(kind, thing)
            return
        if kind in ("album", "artist"):
            self._mu_enter(kind, thing.key)
            return
        songs = [c.data[1] for c in self._mu_page.view.items()
                 if isinstance(c.data, tuple) and c.data[0] == "song"] \
            if self._mu_page is not None else [thing]
        start = next((i for i, t in enumerate(songs) if t.path == thing.path), 0)
        self._mu_play(songs, start)

    def _mu_tracks_of(self, data) -> list[music.Track]:
        kind, thing = data
        if kind == "list":
            return self._mu_list_tracks(thing)
        if kind == "album":
            return list(thing.tracks)
        if kind == "artist":
            return [t for a in thing.albums for t in a.tracks]
        return [thing]

    def _mu_menu(self, card, pos: QPoint) -> None:
        data = getattr(card, "data", None)
        if not isinstance(data, tuple):
            return
        tracks = self._mu_tracks_of(data)
        # Stars and playlists: this computer's, or the server's viewer's.
        own = self._mu_at == OWN or self._mu_who_on()
        m = QMenu(self)
        if data[0] in ("album", "artist", "list"):
            m.addAction(tr("btn_play"), lambda: self._mu_play(tracks))
            m.addAction(tr("music_shuffle"), lambda: self._mu_play(random.sample(tracks,
                                                                                  len(tracks))))
        else:
            m.addAction(tr("btn_play"), lambda: self._mu_activate(card))
        m.addSeparator()
        m.addAction(tr("queue_play_next"), lambda: self._mu_enqueue(tracks, True))
        m.addAction(tr("queue_add"), lambda: self._mu_enqueue(tracks, False))
        if not own:
            m.exec(pos)
            return
        m.addSeparator()
        if data[0] == "list" and data[1]:
            m.addAction(tr("ctx_rename"), partial(self._mu_name_list, old=data[1]))
            m.addAction(tr("btn_remove"), partial(self._mu_delete_list, data[1]))
        else:
            if data[0] == "song" and self._mu_has_stars():
                path = data[1].path
                chosen = song_id(path) in self._mu_stars()
                m.addAction(tr("ctx_remove_from_favorites" if chosen else "ctx_add_to_favorites"),
                            partial(self._mu_toggle_star, path))
            self._mu_list_choices(submenu(m, tr("music_to_list")), tracks)
            if (self._mu_open and self._mu_open[0] == "list" and self._mu_open[1]
                    and data[0] == "song"):
                edit = partial(self._mu_edit_list, self._mu_open[1], data[1].path)
                m.addAction(tr("mitt_move_up_menu"), partial(edit, -1))
                m.addAction(tr("mitt_move_down_menu"), partial(edit, 1))
                m.addAction(tr("music_from_list"), partial(edit, 0))
        m.exec(pos)

    def _mu_enqueue(self, tracks, play_next: bool) -> None:
        self.queue_add(self._mu_rows(tracks), play_next=play_next)
        if self._mu_section() == "queue":
            self._mu_render()

    def _mu_station_play(self, card) -> None:
        it = getattr(card, "data", None)
        if isinstance(it, dict):
            with self._from_pane():
                self._radio_play(it)

    def _mu_station_menu(self, card, pos: QPoint) -> None:
        it = getattr(card, "data", None)
        if isinstance(it, dict):
            with self._from_pane():
                self._radio_context_menu(None, it, at=pos)

    def _mu_add_folder(self) -> None:
        """The calm word's Add folder…: Local files' own, then walked."""
        add = getattr(self, "_local_add_folder", None)
        if callable(add):
            add()
            self._mu_walk()

    # -- the queue --------------------------------------------------------------------------------

    def _mu_queue_index(self, card) -> int:
        n = getattr(card, "data", None)
        q = getattr(self, "_track_queue", []) or []
        return n if isinstance(n, int) and 0 <= n < len(q) else -1

    def _mu_queue_play(self, card) -> None:
        n = self._mu_queue_index(card)
        if n >= 0:
            # Local files and Music share a queue. When it is played here,
            # keep the song origin through later Next and gapless changes.
            with self._from_pane(), self._queue_asks():
                self._track_queue = [
                    {**row, "_music": True, "_song_id": song_id(row["_path"])}
                    if not row.get("_music") and self._np_is_song(row.get("_path")) else row
                    for row in self._track_queue
                ]
                self._play_queued(n)
            self._mu_render()

    def _mu_queue_menu(self, card, pos: QPoint) -> None:
        n = self._mu_queue_index(card)
        if n < 0:
            return
        m = QMenu(self)
        m.addAction(tr("btn_play"), partial(self._mu_queue_play, card))
        m.addAction(tr("music_queue_remove"), partial(self._mu_queue_remove, card))
        m.exec(pos)

    def _mu_queue_set(self, q: list, index: int) -> None:
        self._track_queue = q
        self._track_index = index
        self._queue_explicit = bool(q)
        self._sync_queue_buttons()
        self._mu_render()

    def _mu_queue_move(self, card, at: int) -> None:
        """A song dragged to place *at* (between the songs, 0..len)."""
        src = self._mu_queue_index(card)
        q = list(getattr(self, "_track_queue", []) or [])
        if src < 0 or not 0 <= at <= len(q):
            return
        i = getattr(self, "_track_index", -1)
        item = q.pop(src)
        to = at - 1 if at > src else at
        q.insert(to, item)
        if i == src:
            i = to
        elif src < i <= to:
            i -= 1
        elif to <= i < src:
            i += 1
        self._mu_queue_set(q, i)

    def _mu_queue_nudge(self, card, step: int) -> None:
        src = self._mu_queue_index(card)
        q = getattr(self, "_track_queue", []) or []
        to = src + step
        if src < 0 or not 0 <= to < len(q):
            return
        self._mu_queue_move(card, to + 1 if step > 0 else to)
        page = self._mu_page
        if page is not None:
            items = page.queue.items()
            if 0 <= to < len(items):
                page.queue.setCurrentIndex(page.queue.model_.index(to, 0))

    def _mu_queue_remove(self, card) -> None:
        """A song out of the queue; the one that plays goes on playing, and
        the queue goes on after it."""
        src = self._mu_queue_index(card)
        q = list(getattr(self, "_track_queue", []) or [])
        if src < 0:
            return
        i = getattr(self, "_track_index", -1)
        q.pop(src)
        if src <= i:
            i -= 1
        self._mu_queue_set(q, i)

    def _mu_queue_clear(self) -> None:
        self.queue_clear()
        self._mu_render()
