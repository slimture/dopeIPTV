"""The paired home server's music in the Music place (``MusicServer``, a
base of ui/mw_music.py's mixin; core/server_songs.py reads the server).

Two libraries that never mix: this computer's own music (``OWN``) and the
server's (``SERVER``), each on a shelf of its own (``Shelf``: its songs,
albums and covers) - the place shows one at a time, picked under LIBRARY
in the left column, which is there only while the paired server shares
music with this computer: never for a child's device or a kids profile,
and not while the server cannot be reached (nothing is said of it then).
Shown, the Music place asks the server how its music stands (``look``, on
the pool, at most every ``LOOK_S``); the catalogue is read only once the
server's library is the one shown, again when the server's counts change,
its scan ends or ``RESCAN_S`` passed.

The server's library is the place's own albums, artists, songs and queue;
its playlists and stars are those of the viewer this profile is on the
server (ui/mw_music_viewer.py), none while nobody is chosen. Its header
carries the server's pill, and so does the picture while one of its songs
plays; a server song in the queue says "On the server". A song plays from the server through the
app's relay on loopback (core/server_relay.Relay.music_url: pinned TLS,
Range), under its name in the app - never an address kept anywhere: the
relay's address is made again each time the song starts. Nothing in
History. A cover is the server's JPEG, fetched once into the app's cache
(``COVERS_AT_ONCE`` at a time, the newest ask first) and shown from there;
a miss is asked again later, never kept.
"""
from __future__ import annotations

import hashlib
import os
import time
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QRect, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QListWidgetItem, QStyledItemDelegate

from ..core import music
from ..core.log import log
from ..core.music_lists import song_id
from ..core.workers import run_async
from ..i18n import tr
from .a11y import keyboard_ring
from .theme import P

#: The two libraries.
OWN, SERVER = "own", "server"
#: The library shown last (this computer's choice).
LIB_KEY = "music_library"
#: What a server song's name begins with (core/server_songs.PREFIX - not
#: imported before the server is asked).
PREFIX = "srvmusic:"
#: The server asked how its music stands at most this often (seconds), and
#: every WALK_MS while it still reads its folders and its library shows.
LOOK_S = 60.0
WALK_MS = 3000
#: Its catalogue read again when shown this long after the last read.
RESCAN_S = 10 * 60
#: Covers fetched at once, the most waiting, and how long a miss rests.
COVERS_AT_ONCE = 4
COVERS_WAITING = 200
MISS_S = 300.0
#: A LIBRARY row's count (its albums), for the delegate.
COUNT_ROLE = Qt.ItemDataRole.UserRole + 1


def server_song(path: Any) -> bool:
    """Whether *path* is a server song's name in the app (not a file's)."""
    return isinstance(path, str) and path.startswith(PREFIX)


def tid_of(path: Any) -> str:
    """A server song's id on its server, from its name in the app."""
    return str(path).rpartition("/")[2].partition(".")[0]


class Shelf:
    """One library's songs as the place holds them."""

    __slots__ = ("tracks", "index", "ids", "covers", "inner", "asked", "retry", "lib", "tids")

    def __init__(self) -> None:
        self.tracks: list = []
        self.index: dict = {}
        #: Each song's key in ``index`` by its path.
        self.ids: dict[str, str] = {}
        self.covers: dict[str, str] = {}
        self.inner: dict[str, str] = {}
        self.asked: set[str] = set()
        self.retry: dict[str, float] = {}
        self.lib: Any = None
        #: The server's library: each song's key in ``index`` by its id there.
        self.tids: dict[str, str] = {}


class Sorted:
    """A library's songs sorted out for its shelf - what takes a second or
    two with a hundred thousand songs, so on the worker that read them."""

    __slots__ = ("tracks", "covers", "ids", "index", "tids", "lib")

    def __init__(self, tracks: Any, covers: dict[str, str], at: str = OWN) -> None:
        self.tracks = list(tracks)
        self.covers = dict(covers)
        self.ids = {t.path: song_id(t.path) for t in self.tracks}
        self.index = {self.ids[t.path]: t for t in self.tracks}
        self.tids = {tid_of(t.path): key for key, t in self.index.items()} if at == SERVER \
            else {}
        self.lib = music.Library(self.tracks, self.covers)
        self.lib.folded()


def shelved(name: str) -> property:
    """A part of the shelf shown (the place's lists read and write it)."""
    def get(self: Any) -> Any:
        return getattr(self._mu_shelf_now(), name)

    def put(self: Any, value: Any) -> None:
        setattr(self._mu_shelf_now(), name, value)

    return property(get, put)


class CountedRows(QStyledItemDelegate):
    """A LIBRARY row with how many albums it has at its end, muted - the
    name cut where the count begins -, or a playlist's, without; ringed
    where the keyboard is."""

    def _count(self, index: Any) -> str:
        n = index.data(COUNT_ROLE)
        return str(n) if isinstance(n, int) and n >= 0 else ""

    def initStyleOption(self, option: Any, index: Any) -> None:   # noqa: N802 - Qt hook
        super().initStyleOption(option, index)
        count = self._count(index)
        if count:
            taken = option.fontMetrics.horizontalAdvance(count) + 62
            option.text = option.fontMetrics.elidedText(
                option.text, Qt.TextElideMode.ElideRight, max(24, option.rect.width() - taken))

    def paint(self, painter: Any, option: Any, index: Any) -> None:
        super().paint(painter, option, index)
        keyboard_ring(painter, option)
        count = self._count(index)
        if not count:
            return
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        r = QRect(option.rect).adjusted(18, 0, -18, 0)
        painter.save()
        painter.setFont(option.font)
        painter.setPen(QColor(P["muted"]))
        painter.drawText(r, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignAbsolute
                                | (Qt.AlignmentFlag.AlignLeft if rtl
                                   else Qt.AlignmentFlag.AlignRight)), count)
        painter.restore()


class MusicServer:
    """The server's library beside this computer's (the module's docstring)."""

    _mu_at = OWN
    _mu_srv_state: Any = None
    _mu_srv_sid = ""
    _mu_srv_asking = False
    _mu_srv_asked = 0.0
    _mu_srv_loading = False
    _mu_srv_read: tuple | None = None
    _mu_srv_read_at = 0.0
    _mu_srv_error = ""
    _mu_srv_picked = False
    _mu_srv_timer: QTimer | None = None
    _mu_srv_busy = 0

    # -- the shelves ------------------------------------------------------------------------
    def _mu_shelf_now(self) -> Shelf:
        shelves = self.__dict__.get("_mu_shelves")
        if shelves is None:
            shelves = self._mu_shelves = {OWN: Shelf()}
        return shelves.get(self._mu_at) or shelves[OWN]

    def _mu_shelf(self, at: str) -> Shelf:
        self._mu_shelf_now()
        return self._mu_shelves.setdefault(at, Shelf())

    def _mu_shelf_of(self, path: Any) -> Shelf | None:
        """The shelf a song is on, by its name."""
        self._mu_shelf_now()
        return self._mu_shelves.get(SERVER if server_song(path) else OWN)

    def _mu_track_named(self, path: Any) -> Any:
        """The song *path* names, on whichever shelf it is; None for none."""
        shelf = self._mu_shelf_of(path)
        lib = shelf.lib if shelf is not None else None
        album = lib.album_of.get(path) if lib is not None else None
        return next((t for t in album.tracks if t.path == path), None) if album else None

    # -- may it be had ----------------------------------------------------------------------
    def _mu_srv_paired(self) -> Any:
        """The paired server whose music this computer may have; None for a
        child's device, a kids profile, a device that may not watch."""
        paired = self._hs_paired() if hasattr(self, "_hs_paired") else None
        if paired is None or paired.kids or not paired.may("watch"):
            return None
        kids = getattr(self, "_profile_kids", None)
        if callable(kids) and kids():
            return None
        return paired

    def _mu_srv_offered(self) -> bool:
        """Whether LIBRARY is in the left column: the server shares music
        with this computer, as it last said."""
        paired = self._mu_srv_paired()
        return (paired is not None and self._mu_srv_state is not None
                and paired.sid == self._mu_srv_sid)

    def _mu_srv_gone(self) -> None:
        """No server's music to have (any more): its shelf let go, this
        computer's own library shown."""
        had = self._mu_srv_state is not None or SERVER in self.__dict__.get("_mu_shelves", {})
        self._mu_srv_state = None
        self._mu_srv_sid = ""
        self._mu_srv_read = None
        self._mu_srv_error = ""
        self._mu_srv_loading = False
        self._mu_srv_asked = 0.0        # asked at once when it may be had again
        self._mu_who_reset()
        self.__dict__.get("_mu_shelves", {}).pop(SERVER, None)
        self.__dict__.pop("_mu_srv_kept", None)
        self.__dict__.pop("_mu_srv_waiting", None)
        if self._mu_srv_timer is not None:
            self._mu_srv_timer.stop()
        if self._mu_at == SERVER:
            self._mu_at = OWN
            self._mu_parents.clear()
            self._mu_open = None
            had = True
        if had:
            self._mu_render()

    # -- asking the server ------------------------------------------------------------------
    def _mu_srv_look(self, force: bool = False) -> None:
        """How the server's music stands, asked on the pool (the place's
        show, and every WALK_MS while it reads its folders)."""
        paired = self._mu_srv_paired()
        if paired is None:
            self._mu_srv_gone()
            return
        if paired.sid != self._mu_srv_sid and self._mu_srv_sid:
            self._mu_srv_gone()             # another server now
        now = time.monotonic()
        if self._mu_srv_asking or (not force and self._mu_srv_asked
                                   and now - self._mu_srv_asked < LOOK_S):
            if self._mu_at == SERVER:
                self._mu_srv_fresh()
            return
        self._mu_srv_asking = True

        def work() -> tuple[str, Any]:
            from ..core import server_link, server_songs
            try:
                return "ok", server_songs.look(paired)
            except server_link.LinkError as e:
                return "error", e.code

        def done(got: tuple[str, Any]) -> None:
            self._mu_srv_asking = False
            self._mu_srv_asked = time.monotonic()
            if self._mu_srv_paired() != paired:
                return
            kind, value = got
            if kind == "error":
                # Not reached: what was read before stays as it is, and
                # nothing is said - its own page says it where it shows.
                self._mu_srv_error = str(value)
                if self._mu_at == SERVER:
                    self._mu_render()
                return
            self._mu_srv_error = ""
            if value is None:
                self._mu_srv_gone()
                self._mu_srv_asked = time.monotonic()   # it said so: not again at once
                return
            first = self._mu_srv_state is None
            self._mu_srv_state = value
            self._mu_srv_sid = paired.sid
            if first and self._mu_srv_wanted():
                self._mu_at = SERVER
            self._mu_srv_walk_watch()
            if self._mu_at == SERVER:
                self._mu_srv_fresh()
            elif callable(self.__dict__.get("_mu_who_told")):
                self._mu_who_look()         # Settings shows who one is there
            self._mu_render()

        run_async(self.pool, work, done, lambda _m: done(("error", "unreachable")))

    def _mu_srv_wanted(self) -> bool:
        """The server's library was the one shown last, and nothing was
        picked or opened here since the place came up: it is shown again."""
        page = getattr(self, "_mu_page", None)
        return (str(self.settings.value(LIB_KEY, OWN) or OWN) == SERVER
                and not self._mu_srv_picked and self._mu_open is None
                and (page is None or not page.filter.text()))

    def _mu_srv_walk_watch(self) -> None:
        """While the server still reads its folders and its library shows,
        it is asked again every WALK_MS."""
        state = self._mu_srv_state
        walking = bool(state is not None and state.walking and self._mu_at == SERVER
                       and self._mu_showing())
        timer = self._mu_srv_timer
        if walking and timer is None:
            timer = self._mu_srv_timer = QTimer(self)
            timer.setInterval(WALK_MS)
            timer.timeout.connect(self._mu_srv_walk_tick)
        if timer is not None:
            if walking:
                timer.start()
            else:
                timer.stop()

    def _mu_srv_walk_tick(self) -> None:
        if self._mu_at == SERVER and self._mu_showing():
            self._mu_srv_look(force=True)
        elif self._mu_srv_timer is not None:
            self._mu_srv_timer.stop()

    def _mu_srv_fresh(self) -> None:
        """The catalogue read when none is, when the server's counts
        changed since, or when it is old - and who this profile is there."""
        self._mu_who_look()
        state = self._mu_srv_state
        if state is None or self._mu_srv_loading:
            return
        said = (state.albums, state.tracks, state.walking)
        if (self._mu_srv_read != said
                or time.monotonic() - self._mu_srv_read_at > RESCAN_S):
            self._mu_srv_load(said)

    def _mu_srv_load(self, said: tuple) -> None:
        paired = self._mu_srv_paired()
        if paired is None or self._mu_srv_loading:
            return
        self._mu_srv_loading = True

        def work() -> tuple[str, Any, Any]:
            from ..core import server_link, server_songs
            try:
                tracks = server_songs.catalogue(paired)
            except server_link.LinkError as e:
                return "error", e.code, None
            return "ok", Sorted(tracks, {}, SERVER), self._mu_srv_covers_on_disk()

        def done(got: tuple[str, Any, Any]) -> None:
            self._mu_srv_loading = False
            if self._mu_srv_paired() != paired or self._mu_srv_state is None:
                return
            kind, value, kept = got
            if kind == "error":
                self._mu_srv_error = str(value)
                log.info("music: the server's catalogue was not read (%s)", value)
                if self._mu_at == SERVER:
                    self._mu_render()
                return
            self._mu_srv_error = ""
            self._mu_srv_read = said
            self._mu_srv_read_at = time.monotonic()
            self._mu_srv_kept = kept
            log.info("music: %d songs on the home server", len(value.tracks))
            self._mu_take(value, SERVER)
            # The last status can arrive while a partial catalogue is in flight.
            state = self._mu_srv_state
            if (self._mu_at == SERVER and state is not None
                    and said != (state.albums, state.tracks, state.walking)):
                self._mu_srv_fresh()

        run_async(self.pool, work, done, lambda _m: done(("error", "unreachable", None)))
        if self._mu_at == SERVER:
            self._mu_render()

    # -- picking a library ------------------------------------------------------------------
    def _mu_library_pick(self, which: str) -> None:
        """This computer's library or the server's shown - each where its
        list was left (mw_music's `_mu_spots`), the filter emptied."""
        if which == SERVER and not self._mu_srv_offered():
            which = OWN
        self._mu_srv_picked = True
        if which == self._mu_at:
            self._mu_side_libs_refresh()
            return
        keep = getattr(self, "_mu_spot_keep", None)
        if callable(keep):
            keep()                          # where this library's list was
        self._mu_at = which
        self.settings.setValue(LIB_KEY, which)
        self._mu_parents.clear()
        self._mu_open = None
        page = getattr(self, "_mu_page", None)
        if page is not None and not sip.isdeleted(page):
            if page.filter.text():
                page.filter.blockSignals(True)
                page.filter.clear()
                page.filter.blockSignals(False)
            page.scroll_to_top()
        if which == SERVER:
            self._mu_srv_fresh()
            self._mu_srv_walk_watch()
        self._mu_render()
        back = getattr(self, "_mu_spot_back", None)
        if callable(back):
            back()                          # ...and the other's where it was left

    def _mu_library_for(self, path: Any) -> None:
        """The library *path*'s song is in shown (Now playing's jump)."""
        want = SERVER if server_song(path) else OWN
        if want != self._mu_at and (want == OWN or self._mu_srv_offered()):
            self._mu_library_pick(want)

    def _mu_side_lib_pick(self, item: Any) -> None:
        if item is not None and self._mu_showing():
            self._mu_library_pick(str(item.data(Qt.ItemDataRole.UserRole) or OWN))

    def _mu_side_libs_refresh(self) -> None:
        """LIBRARY in the left column: there while the server shares music,
        each library with its albums' count, the one shown picked."""
        side = getattr(self, "_mu_side_libs", None)
        if side is None:
            return
        offered = self._mu_srv_offered()
        self._mu_side_lib_title.setVisible(offered)
        side.setVisible(offered)
        if not offered:
            return
        paired, state = self._mu_srv_paired(), self._mu_srv_state
        own = self._mu_shelf(OWN).lib
        rows = [(OWN, tr("set_card_this_computer"), len(own.albums) if own is not None else 0),
                (SERVER, f"{tr('hs_title')} · {paired.name}", state.albums)]
        title = tr("local_place_library")
        signature = (tuple(rows), title, P["text2"], P["accent"])
        if self.__dict__.get("_mu_side_libs_sig") != signature:
            self._mu_side_libs_sig = signature
            self._mu_side_lib_title.setText(title.upper())
            side.setAccessibleName(title)
            side.clear()
            for key, name, n in rows:
                icon = (self._action_pixmap("computer", 16, P["text2"]) if key == OWN
                        else self._action_pixmap("server", 16, P["accent"]))
                row = QListWidgetItem(name, side)
                row.setIcon(_icon_of(icon))
                row.setData(Qt.ItemDataRole.UserRole, key)
                row.setData(COUNT_ROLE, n)
                row.setData(Qt.ItemDataRole.AccessibleTextRole,
                            f"{name}, {_albums(n)}")
            side.setFixedHeight(sum(side.sizeHintForRow(i) for i in range(side.count()))
                                + 2 * side.frameWidth() + 2)
        current = 1 if self._mu_at == SERVER else 0
        if side.currentRow() != current:
            side.setCurrentRow(current)

    # -- what the page says -----------------------------------------------------------------
    def _mu_srv_header(self, page: Any, count: str) -> str:
        """The header for the library shown: the server's pill and, with
        the count, that it plays through the server; this computer's named
        as such while there are two to choose from, else as it was."""
        from .list_place import line_of
        paired = self._mu_srv_paired() if self._mu_at == SERVER else None
        page.set_libraries(self._mu_srv_offered())
        if paired is None:
            page.set_origin("", None)
            if self._mu_srv_offered():
                return line_of([tr("set_card_this_computer"), count])
            return count
        page.set_origin(paired.name, self._hs_pill_icon,
                        tr("hs_stream_from", name=f"{tr('hs_title')} · {paired.name}"))
        return line_of([count, tr("music_srv_via")])

    def _mu_srv_note(self, page: Any) -> bool:
        """The calm word of the server's library where it shows nothing;
        False for this computer's library (its own words)."""
        if self._mu_at != SERVER:
            return False
        shelf = self.__dict__.get("_mu_shelves", {}).get(SERVER)
        state = self._mu_srv_state
        if shelf is not None and shelf.tracks:
            page.set_note(tr("music_no_match"))
        elif self._mu_srv_error and not self._mu_srv_loading:
            from .mw_home_server import error_words
            page.set_note(error_words(self._mu_srv_error))
        elif self._mu_srv_loading or shelf is None or (state is not None and state.walking):
            page.set_note(tr("music_srv_walking"))
        else:
            page.set_note(tr("music_srv_none"))
        return True

    # -- playing ----------------------------------------------------------------------------
    def _mu_srv_url(self, path: Any) -> str:
        """The address a server song plays from now - the relay's, made for
        this play - or "" where it cannot be had (not paired with its
        server any more, a kids profile)."""
        paired = self._mu_srv_paired()
        if paired is None or not server_song(path):
            return ""
        from ..core import server_songs
        song = server_songs.parse(path)
        if song is None or song.sid != paired.sid:
            return ""
        try:
            return self._hs_relay_for(paired).music_url(song.tid, song.fmt)
        except OSError as e:
            log.info("music: no relay for a song of the server's (%s)", e)
            return ""

    def _mu_srv_address(self, url: Any) -> bool:
        """Whether *url* is the relay's address of a server song."""
        relay = getattr(self, "_hs_relay", None)
        return bool(relay is not None and relay.owns(url) and "/t_" in str(url))

    def _mu_srv_started(self, url: str) -> None:
        """(mw_queue) A server song was opened: its relay held while it is
        loaded, the server's pill in the picture - no menu, it only says
        where the song is from."""
        self._hs_hold_relay()
        self._mu_srv_pill()

    def _mu_srv_pill(self) -> bool:
        """The server's pill over a server song that plays here; False
        when none does."""
        player = getattr(self, "player", None)
        paired = self._mu_srv_paired()
        url = getattr(player, "current_url", None) if player is not None else None
        if paired is None or not url or not self._mu_srv_address(url):
            return False
        if player.origin_name() != paired.name:
            player.set_origin(paired.name, tip=tr("hs_stream_from", name=paired.name),
                              icon=self._hs_pill_icon)
        return True

    # -- covers -----------------------------------------------------------------------------
    def _mu_srv_cover_folder(self) -> str:
        """The app's own cache's folder of the server's covers - one the
        image loader reads pictures from (core/picture_files.trust)."""
        folder = self.__dict__.get("_mu_srv_covers_at")
        if folder is None:
            from ..core import app_folders, picture_files
            base = app_folders.cache()
            folder = os.path.join(base, "server-music-covers") if base else ""
            if folder:
                picture_files.trust("server-music", [folder])
            self._mu_srv_covers_at = folder
        return folder

    def _mu_srv_covers_on_disk(self) -> frozenset[str]:
        """(a worker) The covers kept from before, by their file names."""
        folder = self._mu_srv_cover_folder()
        try:
            return frozenset(n for n in os.listdir(folder) if n.endswith(".jpg")) if folder \
                else frozenset()
        except OSError:
            return frozenset()

    def _mu_srv_cover_file(self, album: Any) -> tuple[str, str]:
        """(the id of the song whose cover is *album*'s, where it is kept);
        ("", "") for an album that is no server's."""
        folder = self._mu_srv_cover_folder()
        first = album.tracks[0].path if album.tracks else ""
        if not folder or not server_song(first):
            return "", ""
        sid, _, rest = first[len(PREFIX):].partition("/")
        tid = rest.rpartition("/")[2].partition(".")[0]
        name = hashlib.sha256(f"{sid}:{tid}".encode()).hexdigest()[:32] + ".jpg"
        return tid, os.path.join(folder, name)

    def _mu_srv_cover_kept(self, album: Any, shelf: Shelf) -> str:
        """*album*'s cover where the cache has it already ("" else)."""
        _tid, path = self._mu_srv_cover_file(album)
        if path and os.path.basename(path) in self.__dict__.get("_mu_srv_kept", ()):
            shelf.inner[album.key] = path
            return path
        return ""

    def _mu_srv_cover(self, album: Any, shelf: Shelf, then: Any = None) -> None:
        """*album*'s cover asked of the server, once, the newest ask first;
        *then*(path) once it is there."""
        key = album.key
        if key in shelf.inner:
            if then is not None:
                then(shelf.inner[key])
            return
        if key in shelf.asked or shelf.retry.get(key, 0) > time.monotonic():
            return
        tid, path = self._mu_srv_cover_file(album)
        if not tid:
            return
        shelf.asked.add(key)
        waiting = self.__dict__.setdefault("_mu_srv_waiting", [])
        waiting.append((key, tid, path, shelf, then))
        while len(waiting) > COVERS_WAITING:
            old = waiting.pop(0)
            old[3].asked.discard(old[0])
        self._mu_srv_cover_next()

    def _mu_srv_cover_next(self) -> None:
        waiting = self.__dict__.get("_mu_srv_waiting") or []
        paired = self._mu_srv_paired()
        while waiting and self._mu_srv_busy < COVERS_AT_ONCE:
            key, tid, path, shelf, then = waiting.pop()
            if paired is None or self.__dict__.get("_mu_shelves", {}).get(SERVER) is not shelf:
                shelf.asked.discard(key)
                continue
            self._mu_srv_busy += 1
            run_async(self.pool, lambda p=paired, t=tid, f=path: _fetch_cover(p, t, f),
                      lambda ok, k=key, f=path, s=shelf, n=then: self._mu_srv_cover_came(
                          ok, k, f, s, n),
                      lambda _m, k=key, f=path, s=shelf: self._mu_srv_cover_came(
                          False, k, f, s, None))

    def _mu_srv_cover_came(self, ok: bool, key: str, path: str, shelf: Shelf,
                           then: Any) -> None:
        self._mu_srv_busy = max(0, self._mu_srv_busy - 1)
        shelf.asked.discard(key)
        if ok:
            shelf.retry.pop(key, None)
            shelf.inner[key] = path
            kept = self.__dict__.get("_mu_srv_kept") or frozenset()
            self._mu_srv_kept = kept | {os.path.basename(path)}
            if self.__dict__.get("_mu_shelves", {}).get(SERVER) is shelf:
                self._mu_inner_came(key, path, shelf)
                if then is not None:
                    then(path)
        else:
            shelf.retry[key] = time.monotonic() + MISS_S
        self._mu_srv_cover_next()

    def _mu_srv_now_cover(self, item: Any, gen: int) -> None:
        """(Now playing) The cover of the server song that plays, where its
        row had none yet: asked, and shown if that song still plays."""
        path = item.get("_path") if isinstance(item, dict) else None
        shelf = self.__dict__.get("_mu_shelves", {}).get(SERVER)
        album = shelf.lib.album_of.get(path) if shelf is not None and shelf.lib else None
        if album is None:
            return

        def show(cover: str) -> None:
            if gen == getattr(self, "_np_gen", 0):
                self._np_fetch(cover, gen)

        self._mu_srv_cover(album, shelf, show)


def _albums(n: int) -> str:
    return tr("music_count_albums_one" if n == 1 else "music_count_albums", n=n)


def _icon_of(picture: Any) -> Any:
    from PyQt6.QtGui import QIcon
    return picture if isinstance(picture, QIcon) else QIcon(picture)


def _fetch_cover(paired: Any, tid: str, path: str) -> bool:
    """(a worker) The cover of the song *tid* from the server into *path*,
    this user's alone; False for none."""
    from ..core import server_link, server_songs
    try:
        data = server_songs.cover(paired, tid)
    except server_link.LinkError:
        return False
    if not data:
        return False
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        part = path + ".part"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(part, path)
    except OSError:
        return False
    return True
