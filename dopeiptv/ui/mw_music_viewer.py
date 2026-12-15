"""Who this computer is on the paired home server, in the Music place
(``MusicViewer``, a base of ui/mw_music.py's mixin; core/server_viewer.py
and core/server_songs.py ask the server, ui/server_viewer_dialog.py shows
the choice).

The server keeps playlists and starred songs for each of the household's
profiles, and a paired device says which of them it is. Each profile of
this computer's has its own answer (``KEY``, the profile's own setting -
this computer's: never synced, never in a backup), found without asking
where it can be (core/server_viewer.pick: the one chosen before, a
namesake, the household's only grown-up profile) and never past a PIN,
which is the person's to give. Nobody found, nothing pops up: the
server's Playlists say so with "Choose who you are…", and the left column
too. Chosen, the server's library has what its viewer has there:
Playlists (and ★ Favorite songs, where the server keeps stars), the star
on its songs, Add to playlist - and the avatar beside PLAYLISTS says who,
a click changes it. Never for a kids profile or a child's device, which
have no server music at all (mw_music_server).

Nothing is kept here: the viewer's playlists and stars (``Book``) are read
when the server's library shows, again after ``BOOK_S`` and after each
change. Changes go to the server one at a time (``_mu_book_do``), each
made from the playlist as it was last read there - one a phone changed
meanwhile is refused by the server (its revision), read again and said. A
star shows at once and is confirmed by the answer.
"""
from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from . import message_box
from .mw_music_server import SERVER, server_song, tid_of

#: core/server_viewer.KEY (not imported before the server is asked).
KEY = "home_server_viewer"
#: The viewer's playlists and stars read again when shown this long after
#: the last read; who one is asked again that long after nobody was found.
BOOK_S = 20.0
#: The playlist an older phone kept its stars in (core/server_songs.STAR_LIST).
STAR_LIST = "Star"
#: A playlist's most songs (the server's own limit).
SONGS_MAX = 2000
#: The avatar beside PLAYLISTS.
AVATAR = 18
#: The left column's row that asks who one is, in the playlists' place.
WHO_ROW = "\x00who"

#: ``_mu_who_state``: not asked yet, a viewer chosen, the person has to
#: say, not reached, a server without playlists. It stays what it was while
#: the server is asked again (``_mu_who_busy``): nothing flickers.
NEW, READY, ASK, ERROR, NONE = "", "ready", "ask", "error", "none"


def avatar_icon(viewer: Any, side: int = AVATAR, dpr: float = 1.0) -> QIcon:
    """*viewer*'s avatar as a small icon."""
    from .profiles_ui import paint_avatar
    pm = QPixmap(round(side * dpr), round(side * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    paint_avatar(p, QRectF(0.5, 0.5, side - 1, side - 1), viewer, side * 0.3)
    p.end()
    return QIcon(pm)


class MusicViewer:
    """The server's viewer and what is theirs (the module's docstring)."""

    _mu_who: Any = None
    _mu_who_of: tuple = ()
    _mu_who_state = NEW
    _mu_who_busy = False
    #: One more with each reset: an answer asked for before it is dropped.
    _mu_who_gen = 0
    _mu_who_at = 0.0
    _mu_who_error = ""
    _mu_viewers: Any = None
    _mu_book: Any = None
    _mu_book_at = 0.0
    _mu_book_busy = False

    # -- who ----------------------------------------------------------------------------------
    def _mu_who_key(self) -> tuple:
        """(the server, this computer's profile) the choice is of; () while
        there is no server's music to have."""
        paired = self._mu_srv_paired()
        if paired is None:
            return ()
        profile = getattr(self, "_profile", None)
        p = profile() if callable(profile) else None
        return (paired.sid, p.id if p is not None else "")

    def _mu_who_reset(self, key: tuple = ()) -> None:
        self._mu_who = None
        self._mu_who_of = key
        self._mu_who_state = NEW
        self._mu_who_busy = False
        self._mu_book_busy = False
        self._mu_who_gen += 1
        self._mu_who_at = 0.0
        self._mu_who_error = ""
        self._mu_viewers = None
        self._mu_book = None
        self._mu_book_at = 0.0
        self.__dict__.pop("_mu_book_ops", None)
        self.__dict__.pop("_mu_srv_lists_kept", None)

    def _mu_who_on(self) -> bool:
        """Whether the server's library has its viewer's playlists: one is
        chosen for this profile on this server, and theirs was read."""
        return bool(self._mu_who is not None and self._mu_book is not None
                    and self._mu_who_of and self._mu_who_of == self._mu_who_key())

    def _mu_stars_kept(self) -> bool:
        """... and their starred songs: the server keeps stars."""
        state = self._mu_srv_state
        return bool(state is not None and state.stars and self._mu_who_on())

    def _mu_who_look(self, force: bool = False) -> None:
        """Who this profile is on the server, found without asking where it
        can be, and what is theirs there - on the pool (the server's
        library shown, a profile switched to, the place shown again)."""
        key = self._mu_who_key()
        if key != self._mu_who_of:
            self._mu_who_reset(key)
        if not key or self._mu_srv_state is None or self._mu_who_busy:
            return
        if self._mu_who_state == NONE:
            return
        now = time.monotonic()
        if self._mu_who_state == READY:
            if force or now - self._mu_book_at > BOOK_S:
                self._mu_book_read()
            return
        if not force and self._mu_who_at and now - self._mu_who_at < BOOK_S:
            return
        paired = self._mu_srv_paired()
        mine = str(self.settings.value(KEY, "") or "")
        profile = getattr(self, "_profile", None)
        p = profile() if callable(profile) else None
        name = p.name if p is not None else ""
        many = getattr(self, "_profile_many", None)
        alone = not (callable(many) and many())
        stars = bool(self._mu_srv_state.stars)
        gen = self._mu_who_gen
        self._mu_who_busy = True

        def work() -> tuple:
            from ..core import server_link, server_songs, server_viewer
            try:
                have = server_viewer.viewers(paired)
            except server_link.LinkError as e:
                # A server from before it kept anything by profile has no
                # such list: it has no playlists to show.
                return ("none" if e.code == server_link.NOT_FOUND else "error"), e.code, None, None
            try:
                pid, put = server_viewer.pick(have, server_viewer.kept(mine, paired.sid),
                                              name, alone)
                who = have.of(pid)
                if who is not None and put:
                    try:
                        who = server_viewer.choose(paired, pid)
                    except server_viewer.PinError:
                        who = None          # a PIN set since: the person's to give
                book = server_songs.book(paired, stars) if who is not None else None
            except server_link.LinkError as e:
                return "error", e.code, None, None
            return "ok", have, who, book

        def done(got: tuple) -> None:
            if gen != self._mu_who_gen:
                return                      # asked for another profile or server
            self._mu_who_busy = False
            self._mu_who_at = time.monotonic()
            kind, have, who, book = got
            if kind != "ok":
                # A server without playlists has none to show; one not
                # reached says so where its playlists would be.
                self._mu_who_state = NONE if kind == "none" else ERROR
                self._mu_who_error = str(have)
                log.info("music: who this computer is on the server was not read (%s)", have)
            else:
                self._mu_viewers = have
                if who is None:
                    self._mu_who_state = ASK
                else:
                    self._mu_who_took(paired, who, book)
            self._mu_who_changed()

        run_async(self.pool, work, done, lambda _m: done(("error", "unreachable", None, None)))

    def _mu_who_took(self, paired: Any, who: Any, book: Any) -> None:
        """*who* is this profile on the server from now on: kept, and what
        is theirs shown."""
        self._mu_who, self._mu_book = who, book
        self._mu_book_at = time.monotonic()
        self._mu_who_state = READY
        self._mu_who_error = ""
        want = f"{paired.sid}:{who.id}"
        if str(self.settings.value(KEY, "") or "") != want:
            self.settings.setValue(KEY, want)
            log.info("music: this profile is one of the household's on the home server")

    def _mu_who_changed(self) -> None:
        """Who one is, or what is theirs, changed: the place, the left
        column and what plays say it again."""
        opened = getattr(self, "_mu_open", None)
        if self._mu_at == SERVER and opened is not None and opened[0] == "list":
            # The playlist shown is not theirs (any more): back to them all.
            gone = opened[1] not in self._mu_lists() if opened[1] else not self._mu_has_stars()
            if gone:
                self._mu_open = None
                self._mu_parents.clear()
        if self._mu_showing():
            self._mu_render()
        self._mu_np_stars()
        told = self.__dict__.get("_mu_who_told")
        if callable(told):
            try:
                told()
            except RuntimeError:            # its page went with Settings
                self.__dict__.pop("_mu_who_told", None)

    def _mu_np_stars(self) -> None:
        """Now playing's stars: this computer's and the server's viewer's,
        and whether the song that plays has one."""
        player = getattr(self, "player", None)
        now = player.now_playing() if player is not None else None
        if now is None or not getattr(now, "music", False):
            return
        lp = getattr(self, "_last_playback", None) or {}
        item = lp.get("item") if isinstance(lp.get("item"), dict) else {}
        self._np_update(favorites=frozenset(self._mu_all_stars()),
                        stars=not item.get("_srv_song") or self._mu_stars_kept())

    def _mu_all_stars(self) -> list[str]:
        """Every starred song the app knows of: this computer's and, of the
        server's library, its viewer's."""
        return [*self._mu_stars("own"), *self._mu_srv_stars()]

    def _mu_who_viewer(self) -> Any:
        """Who this profile is on the server (Settings' row); None for
        nobody."""
        return self._mu_who if self._mu_who_on() else None

    def _mu_who_words(self) -> str:
        """... and their name ("" for nobody)."""
        return self._mu_who.name if self._mu_who_on() else ""

    def _mu_who_known(self) -> bool:
        """Whether the server said who this profile is there, or that the
        person has to say (Settings shows its row then)."""
        return bool(self._mu_who_of and self._mu_who_of == self._mu_who_key()
                    and self._mu_who_state in (READY, ASK))

    def _mu_who_wanted(self, told: Any) -> None:
        """(Settings > Home server) Its row of who one is shows: *told*()
        once that is known and when it changes, asked now; None as the
        page goes."""
        if told is None:
            self.__dict__.pop("_mu_who_told", None)
            return
        self._mu_ready()
        self._mu_who_told = told
        if self._mu_srv_state is None:
            self._mu_srv_look()             # its answer asks who (mw_music_server)
        else:
            self._mu_who_look()

    def _mu_who_parent(self) -> Any:
        """The window a question of who one is belongs to: Settings while
        it is asked from there."""
        from PyQt6.QtWidgets import QApplication
        return QApplication.activeModalWidget() or self

    # -- choosing -----------------------------------------------------------------------------
    def _mu_who_choose(self) -> None:
        """"Choose who you are…": the household's profiles asked of the
        server, then shown to pick from."""
        key, paired = self._mu_who_key(), self._mu_srv_paired()
        if paired is None or not key or self.__dict__.get("_mu_who_picking"):
            return
        if key != self._mu_who_of:
            self._mu_who_reset(key)
        gen = self._mu_who_gen
        self._mu_who_picking = True

        def work() -> tuple:
            from ..core import server_link, server_viewer
            try:
                return "ok", server_viewer.viewers(paired)
            except server_link.LinkError as e:
                return "error", e.code

        def done(got: tuple) -> None:
            self._mu_who_picking = False
            if gen != self._mu_who_gen or self._mu_who_key() != key:
                return
            kind, value = got
            if kind == "error":
                from .mw_home_server import error_words
                self._show_toast(error_words(str(value)))
                return
            self._mu_viewers = value
            if not value.items:
                self._show_toast(tr("hs_err_other"))
                return
            picked = self._mu_who_dialog(paired, value)
            if picked is not None:
                self._mu_who_take(picked)

        run_async(self.pool, work, done, lambda _m: done(("error", "unreachable")))

    def _mu_who_dialog(self, paired: Any, viewers: Any) -> Any:
        """The profile picked in the window of them; None when closed."""
        from .server_viewer_dialog import ViewerDialog
        current = self._mu_who.id if self._mu_who_on() else ""
        dlg = ViewerDialog(self._mu_who_parent(), f"{tr('hs_title')} · {paired.name}",
                           viewers.items, current)
        try:
            return dlg.picked if dlg.exec() else None
        finally:
            dlg.deleteLater()

    def _mu_who_pin(self, viewer: Any) -> str | None:
        from .profiles_ui import ask_pin
        return ask_pin(self._mu_who_parent(), viewer.name,
                       tr("profile_enter_pin", name=viewer.name), longest=64)

    def _mu_who_take(self, viewer: Any, pin: str = "") -> None:
        """This profile is *viewer* on the server: its PIN asked for where
        it has one, a wrong one said and asked again."""
        key, paired = self._mu_who_key(), self._mu_srv_paired()
        if paired is None or not key:
            return
        if viewer.pin and not pin:
            given = self._mu_who_pin(viewer)
            if not given:
                return
            pin = given
        state = self._mu_srv_state
        stars = bool(state is not None and state.stars)
        gen = self._mu_who_gen

        def work() -> tuple:
            from ..core import server_link, server_songs, server_viewer
            try:
                who = server_viewer.choose(paired, viewer.id, pin)
            except server_viewer.PinError as e:
                return "pin", e.kind, e.wait
            except server_link.LinkError as e:
                return "error", e.code, None
            try:
                return "ok", who, server_songs.book(paired, stars)
            except server_link.LinkError as e:
                return "ok", who, e.code

        def done(got: tuple) -> None:
            if gen != self._mu_who_gen or self._mu_who_key() != key:
                return
            kind, value, more = got
            if kind == "pin":
                self._mu_who_pin_said(viewer, str(value), int(more or 0))
                return
            if kind == "error":
                from .mw_home_server import error_words
                self._show_toast(error_words(str(value)))
                return
            self.__dict__.pop("_mu_book_ops", None)
            if isinstance(more, str):
                # Chosen, but theirs was not read: kept, and read later.
                self.settings.setValue(KEY, f"{paired.sid}:{value.id}")
                self._mu_who, self._mu_book = None, None
                self._mu_who_state = NONE if more == "not_found" else ERROR
                self._mu_who_error = more
                self._mu_who_at = time.monotonic()
            else:
                self._mu_who_took(paired, value, more)
            self._mu_who_changed()

        run_async(self.pool, work, done, lambda _m: done(("error", "unreachable", None)))

    def _mu_who_pin_said(self, viewer: Any, kind: str, wait: int) -> None:
        """A PIN the server did not take: wanted (asked for), wrong (said,
        with the wait that follows, and asked again), or to wait for."""
        if kind == "needed":
            self._mu_who_take(replace(viewer, pin=True))
            return
        if kind == "wait" or (kind == "wrong" and wait > 0):
            words = tr("pin_wait", n=max(1, wait))
            if kind == "wrong":
                words = tr("msg_wrong_pin") + "\n\n" + words
            message_box.warning(self._mu_who_parent(), viewer.name, words)
            return
        message_box.warning(self._mu_who_parent(), viewer.name, tr("msg_wrong_pin"))
        self._mu_who_take(replace(viewer, pin=True))

    # -- what is theirs, as the place holds it ------------------------------------------------
    def _mu_srv_lists(self) -> dict[str, list[str]]:
        """The viewer's playlists as the place's own: each name with its
        songs' keys in the server's shelf - a song the catalogue read here
        does not have (yet) left out."""
        if not self._mu_who_on():
            return {}
        book, tids = self._mu_book, self._mu_shelf(SERVER).tids
        kept = self.__dict__.get("_mu_srv_lists_kept")
        if kept is None or kept[0] is not book or kept[1] is not tids:
            lists = {r.name: [tids[t] for t in book.songs.get(r.id, ()) if t in tids]
                     for r in book.lists}
            kept = self._mu_srv_lists_kept = (book, tids, lists)
        return dict(kept[2])

    def _mu_srv_stars(self) -> list[str]:
        """The viewer's starred songs' keys in the server's shelf."""
        if not self._mu_stars_kept():
            return []
        tids = self._mu_shelf(SERVER).tids
        return [tids[t] for t in self._mu_book.stars if t in tids]

    def _mu_who_note(self, page: Any) -> bool:
        """The calm word of the server's playlists where they show nothing;
        False anywhere else."""
        if self._mu_at != SERVER or self._mu_scope() != "lists":
            return False
        words = page.filter.text().strip()
        state = self._mu_who_state
        if state == READY and self._mu_who_on():
            if self._mu_open == ("list", "") and not words:
                page.set_note(tr("music_star_hint"))
            else:
                page.set_note(tr("music_no_match" if words else "music_list_hint"))
        elif state == ASK:
            page.set_note_kind("who")
            page.set_note(tr("hs_viewer_none"), action=True)
        elif state == ERROR:
            from .mw_home_server import error_words
            page.set_note(error_words(self._mu_who_error))
        else:
            page.set_note("")
        return True

    def _mu_note_action(self) -> None:
        """The calm word's button: Add folder… for this computer's library,
        Choose who you are… for the server's."""
        if self._mu_at == SERVER:
            self._mu_who_choose()
        else:
            self._mu_add_folder()

    def _mu_side_who_refresh(self) -> tuple[bool, bool]:
        """The left column's avatar beside PLAYLISTS: who this profile is
        on the server, while its library shows. (whether the playlists show
        there, whether "Choose who you are…" does in their place)."""
        own = self._mu_at != SERVER
        on = not own and self._mu_who_state == READY and self._mu_who_on()
        ask = not own and self._mu_who_state == ASK
        who = getattr(self, "_mu_side_who", None)
        if who is not None:
            who.setVisible(on)
            if on:
                v = self._mu_who
                mark = (v.id, v.name, v.colour, v.emoji)
                if self.__dict__.get("_mu_side_who_mark") != mark:
                    self._mu_side_who_mark = mark
                    who.setIcon(avatar_icon(v, AVATAR, who.devicePixelRatioF() or 1.0))
                    who.setIconSize(QSize(AVATAR, AVATAR))
                    words = tr("hs_viewer_as", name=v.name)
                    who.setAccessibleName(words)
                    from .widgets import plain_text
                    who.setToolTip(plain_text(words))    # a name from the server: never markup
        return own or on, ask

    # -- changing what is theirs --------------------------------------------------------------
    def _mu_book_read(self) -> None:
        """Theirs read again (what a phone changed meanwhile)."""
        if not self._mu_book_busy and not self.__dict__.get("_mu_book_ops"):
            self._mu_book_do(None)

    def _mu_book_do(self, op: Any, then: Any = None) -> None:
        """A change to the viewer's own on the server - *op*(server_songs,
        paired, book) on the pool, from the playlists as last read - one at
        a time; theirs read again after it, then *then*()."""
        self.__dict__.setdefault("_mu_book_ops", []).append((op, then))
        self._mu_book_next()

    def _mu_book_next(self) -> None:
        ops = self.__dict__.get("_mu_book_ops") or []
        if self._mu_book_busy or not ops:
            return
        key, paired, book = self._mu_who_key(), self._mu_srv_paired(), self._mu_book
        if paired is None or not self._mu_who_on():
            ops.clear()
            return
        op, then = ops.pop(0)
        state = self._mu_srv_state
        stars = bool(state is not None and state.stars)
        gen = self._mu_who_gen
        self._mu_book_busy = True

        def work() -> tuple:
            from ..core import server_link, server_songs
            failed = None
            try:
                if op is not None:
                    op(server_songs, paired, book)
            except server_link.LinkError as e:
                failed = e
            try:
                return failed, server_songs.book(paired, stars, before=book)
            except server_link.LinkError as e:
                return failed or e, None

        def done(got: tuple) -> None:
            if gen != self._mu_who_gen:
                return                      # another profile's or server's by now
            self._mu_book_busy = False
            waiting = self.__dict__.get("_mu_book_ops") or []
            if self._mu_who_key() != key or self._mu_who is None or self._mu_book is None:
                waiting.clear()
                return
            failed, new = got
            if new is not None:
                if waiting:
                    # Stars set since show as they were set: their own
                    # answers are still to come.
                    new = replace(new, stars=self._mu_book.stars)
                self._mu_book = new
                self._mu_book_at = time.monotonic()
            if failed is not None:
                self._mu_book_failed(failed, said=op is not None)
            elif then is not None:
                then()
            self._mu_who_changed()
            self._mu_book_next()

        def crashed(_m: Any) -> None:
            from ..core import server_link
            done((server_link.LinkError(server_link.UNREACHABLE), None))

        run_async(self.pool, work, done, crashed)

    def _mu_book_failed(self, e: Any, said: bool) -> None:
        """A change the server did not take (or theirs not read): why, in
        the person's words - nothing said of a quiet read."""
        from ..core import server_songs
        why = server_songs.refusal(e)
        if why == server_songs.NO_VIEWER:
            # The choice is gone there (the profile's PIN changed, or the
            # profile went): the person says who again.
            self._mu_who, self._mu_book = None, None
            self._mu_who_state = ASK
            self._mu_who_at = time.monotonic()
            self.__dict__.pop("_mu_book_ops", None)
        if not said:
            log.info("music: the viewer's playlists were not read again (%s)", e.code)
            return
        if why == server_songs.NO_VIEWER:
            self._show_toast(tr("hs_viewer_none"))
        elif why == server_songs.CHANGED:
            self._show_toast(tr("music_list_changed"))
        elif why == server_songs.EXISTS:
            self._show_toast(tr("music_list_exists"))
        else:
            from .mw_home_server import error_words
            self._show_toast(error_words(e.code))

    def _mu_srv_star(self, path: str) -> None:
        """A server song's star set or taken away: shown at once, sent."""
        if not self._mu_stars_kept() or not server_song(path):
            return
        tid, book = tid_of(path), self._mu_book
        want = tid not in book.stars
        stars = (tid, *book.stars) if want else tuple(t for t in book.stars if t != tid)
        self._mu_book = replace(book, stars=stars)
        self._mu_who_changed()
        self._mu_book_do(lambda ss, p, _b: ss.set_star(p, tid, want))

    def _mu_srv_name_list(self, tracks: Any = (), old: str = "") -> None:
        """A new playlist of the viewer's (with *tracks*), or *old* renamed."""
        if not self._mu_who_on():
            return
        title = tr("ctx_rename" if old else "pl_dropped_title")
        name, ok = message_box.get_text(self, title, tr("playlist_name"), text=old, max_length=100)
        name = " ".join(name.split())
        if not ok or not name or name == old or not self._mu_who_on():
            return
        taken = any(name.casefold() == r.name.casefold() for r in self._mu_book.lists
                    if r.name != old)
        if taken or name == STAR_LIST:
            message_box.warning(self, title, tr("music_list_exists"))
            return
        tids = list(dict.fromkeys(tid_of(t.path) for t in tracks
                                  if server_song(t.path)))[:SONGS_MAX]

        def op(ss: Any, paired: Any, book: Any) -> None:
            if not old:
                ss.make_list(paired, name, tids)
                return
            ss.put_list(paired, _row(book, old), name, book.songs.get(_row(book, old).id, ()))

        def then() -> None:
            if self._mu_showing() and self._mu_at == SERVER and self._mu_scope() == "lists":
                self._mu_page.filter.clear()
                self._mu_focus("list:" + name)

        self._mu_book_do(op, then)

    def _mu_srv_delete_list(self, name: str) -> None:
        if self._mu_who_on() and message_box.confirm(
                self, tr("btn_remove"), tr("music_delete_list", name=name), default_yes=False):
            self._mu_book_do(lambda ss, p, b: ss.delete_list(p, _row(b, name)))

    def _mu_srv_add_list(self, name: str, tracks: Any) -> None:
        if not self._mu_who_on():
            return
        more = [tid_of(t.path) for t in tracks if server_song(t.path)]

        def op(ss: Any, paired: Any, book: Any) -> None:
            row = _row(book, name)
            tids = list(dict.fromkeys([*book.songs.get(row.id, ()), *more]))
            if len(tids) > SONGS_MAX:
                from ..core import server_link
                raise server_link.LinkError(server_link.INVALID)
            ss.put_list(paired, row, name, tids)

        self._mu_book_do(op, lambda: self._show_toast(tr("music_added_list", name=name)))

    def _mu_srv_edit_list(self, name: str, path: str, step: int) -> None:
        """A song of the playlist *name* a place up or down (*step*) - past
        songs the catalogue here does not show -, or taken out of it (0)."""
        if not self._mu_who_on():
            return
        tid, known = tid_of(path), self._mu_shelf(SERVER).tids

        def op(ss: Any, paired: Any, book: Any) -> None:
            row = _row(book, name)
            rows = list(book.songs.get(row.id, ()))
            if tid not in rows:
                return
            i = rows.index(tid)
            if step:
                j = i + step
                while 0 <= j < len(rows) and rows[j] not in known:
                    j += step
                if not 0 <= j < len(rows):
                    return
                rows[i], rows[j] = rows[j], rows[i]
            else:
                rows.pop(i)
            ss.put_list(paired, row, name, rows)

        self._mu_book_do(op, (lambda: self._mu_focus("song:" + path)) if step else None)


def _row(book: Any, name: str) -> Any:
    """The playlist *name* of *book*; LinkError(NOT_FOUND) once it is gone."""
    row = book.named(name)
    if row is None:
        from ..core import server_link
        raise server_link.LinkError(server_link.NOT_FOUND)
    return row
