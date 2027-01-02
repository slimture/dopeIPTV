"""MainWindow mixin: the desktop as a remote of a dopeIPTV server at home
(docs/design/server-api.md, steps 2 and 3 of its build order;
core/server_link.py speaks to it, core/server_relay.py plays from it).

**Before pairing** nothing of it shows but its page in Settings, under
SERVICES (the maintainer's decision 6): Find (core/server_find.py, only as
the person presses it), an address, the code the server shows and a name
for this computer there - Pair. **Once paired** that page says which
server, its key and what this computer may there; its status - channels at
once, who watches what, what records and comes next, its disk - and, for a
computer that may run the server, its devices, asked every
``STATUS_EVERY_MS`` only while the
page is on screen (``_HsShown``: no timer runs while it is not); Pair again
and Forget (the pairing taken away on the server too, where it answers).

**The server's recordings** are a library of their own in Recordings,
beside this computer's, as Music has them (ui/mw_rec_server.py: LIBRARY in
the left column, the server's pill in the header, what it records now and
next); played from it through the
app's own relay on loopback (``Range``, finished recordings alone, the
server's rule; held while the in-app player has one loaded, however long it
is paused, and closed as that playback ends - ``_hs_hold_look``), with their resume points and watched marks this profile's
under the server's id and the recording's (decision 10); deleted from it
with ``admin`` alone, asked first. A kids profile, and a computer paired as
a child's device, see none of it (a kids profile plays no recording:
mw_profiles' KIDS_NEVER - decisions 3 and 4).

**Recording on the server** (step 3): while this computer may record there
and Record on the server is on (``home_server_record``, the default once
paired), a programme to come of a source the server serves (``_hs_takes``:
its id among the server's, as last asked, or - a playlist added on each
computer - the server's of the same account, ``_hs_rec_source``, sent under
that id; the channel's name sent with it,
which the server compares - a legacy "default" id may be another provider
there) is scheduled on the server -
padded there as its Settings > Recording says - and a series rule made in
"Record series…" goes there too (its box, ticked by default); the record
menu offers Schedule on the server first. The server records with a
connection of its own: on an account of one connection, or of a number not
known, the person is asked first (``_hs_connection_ok``). A server that does
not take it says why, and recording on this computer is offered then. What plays now is
recorded here as before (the player's own stream: no connection more).
Only one recorder records a job: the server's alone for what is made there
(services/server_rec.py) - this window never holds it.

Everything the server says is plain text; the token is never logged; the
window's thread never waits for the network (core/workers.run_async).
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QTimer
from PyQt6.QtWidgets import QComboBox, QLabel, QLineEdit, QMenu, QPushButton

from ..core.log import log
from ..core.privacy import for_log
from ..core.workers import run_async
from ..i18n import tr
from . import message_box
from .mw_home_activity import _HomeActivityMixin, watching_words
from .mw_home_tv import _HomeTvMixin
from .mw_home_wake import _HomeWakeMixin, wake_learnt, wake_words
from .notices import hub_of
from .qt_i18n import format_when

if TYPE_CHECKING:
    from ..core import server_link as sl_types

#: How often the Home server page asks the server how it is, while shown.
STATUS_EVERY_MS = 15_000
#: How long the server's sources, as last asked, stand before they are asked
#: again (as the record menu or the guide's Record needs them).
SOURCES_KEEP_S = 600.0
#: How often what this computer may do on the server is asked again while
#: the server's activity is shown.
LEARN_S = 60.0
#: While the in-app player has a recording of the server loaded, how often
#: the window looks whether it still has (the relay held until it has not).
HOLD_LOOK_MS = 5_000
#: A LinkError's code (core/server_link.py, imported only once it is
#: needed - the start stays light) and its words.
_ERRORS = {"address": "hs_err_address", "unreachable": "hs_err_unreachable",
           "not_server": "hs_err_not_server", "code": "hs_err_code",
           "expired": "hs_err_expired", "refused": "hs_err_refused",
           "wrong_server": "hs_err_wrong_server", "wrong_key": "hs_err_wrong_key",
           "gone": "hs_err_gone", "scope": "hs_err_scope", "kids": "hs_err_scope",
           "busy": "hs_err_busy", "disk_full": "hs_err_disk_full",
           "devices_full": "hs_err_devices_full"}
#: Why a pairing did not come about with its code still good - it never
#: reached the server, or the server had no room: put back in its field.
_CODE_KEPT = ("unreachable", "address", "not_server", "busy", "code", "devices_full")


#: core/server_link.K_PAIRED, read before that module is imported: with
#: nothing paired none of the link's modules is (tests/test_lazy_imports.py).
_K_PAIRED = "home_server"


def code_where() -> str:
    """Where a server shows its pairing code, as the person finds it."""
    path = " \u203a ".join(tr(k) for k in ("settings_title", "hs_title", "srv_app", "srv_pair_new"))
    return tr("hs_code_where", path=path)


def _sl() -> Any:
    from ..core import server_link
    return server_link


def error_words(code: str) -> str:
    """What a LinkError's code is said as."""
    return tr(_ERRORS.get(code, "hs_err_other"))


def pair_again_words(err: Any) -> str:
    """The words where pairing again is what helps - the server no longer
    knows this computer, or shows another key (*err* a LinkError or its
    code) -, "" for any other failure."""
    code = getattr(err, "code", err)
    return error_words(code) if code in ("gone", "wrong_key") else ""


def _learnt(paired: Any) -> Any:
    """core/server_link.learn on a worker: the pairing with what the server
    says now of reaching it from away and of what this computer may do
    there, or None when it could not be asked."""
    sl = _sl()
    try:
        return sl.learn(paired)
    except sl.LinkError as e:
        log.debug("home server: what it says of this computer not asked (%s)", e.code)
        return None


def where_words(paired: Any) -> str:
    """How the paired server answered last, in words: from away over the
    internet, or at home - and whether it is reachable from away too."""
    sl = _sl()
    got = sl.where(paired)
    if got == "away":
        return tr("hs_where_away")
    if got == "home":
        away = getattr(paired, "away", None)
        return tr("hs_where_both" if away is not None and away.outside else "hs_where_home")
    return ""


def _try(fn: Callable[[], Any]) -> Callable[[], tuple[str, Any]]:
    """*fn* for a worker: ("ok", its answer) or ("err", a LinkError's code)."""
    def run() -> tuple[str, Any]:
        try:
            return "ok", fn()
        except _sl().LinkError as e:
            return "err", e.code
    return run


def _tell_tv_library(win: Any) -> None:
    """TV mode's Library has the server's as long as this computer may."""
    try:
        getattr(win, "_tvl_server_changed", lambda: None)()
    except Exception as e:  # noqa: BLE001 - its tabs as they were
        log.debug("home server: TV mode's Library not drawn again: %s", e)


class _HsShown(QObject):
    """Calls *on_show* and *on_hide* as the widget it watches is shown and
    hidden (the Home server page's status: asked only while it is seen)."""

    def __init__(self, widget: Any, on_show: Callable[[], None],
                 on_hide: Callable[[], None]) -> None:
        super().__init__(widget)
        self._show, self._hide = on_show, on_hide
        widget.installEventFilter(self)

    def eventFilter(self, obj: Any, ev: Any) -> bool:  # noqa: N802 - Qt's name
        t = ev.type()
        if t == QEvent.Type.Show:
            self._show()
        elif t == QEvent.Type.Hide:
            self._hide()
        return False


class _HomeServerMixin(_HomeWakeMixin, _HomeTvMixin, _HomeActivityMixin):
    """MainWindow mixin: the home server's remote."""

    _hs_cache: tuple[str, str, Any] | None = None
    _hs_relay: Any = None
    _hs_relay_external: bool = False
    _hs_hold_timer: QTimer | None = None
    _hs_sources_at: float = -1e9
    _hs_learn_at: float = -1e9

    # -- the pairing ------------------------------------------------------------------
    def _hs_paired(self) -> sl_types.Paired | None:
        """The server this computer paired with, as the settings hold it -
        None, with nothing imported, when nothing is paired."""
        raw = str(self.settings.value(_K_PAIRED, "") or "")
        if not raw:
            self._hs_cache = None
            return None
        sl = _sl()
        tok = str(self.settings.value(sl.K_TOKEN, "") or "")
        have = self._hs_cache
        if have is not None and have[0] == raw and have[1] == tok:
            return have[2]
        paired = sl.load(self.settings)
        self._hs_cache = (raw, tok, paired)
        return paired

    def _hs_set(self, paired: sl_types.Paired | None) -> None:
        """Paired with *paired* from now on, or with none: kept or forgotten,
        the relay told, the server's recordings asked again."""
        self._hs_follow_stop()
        self._hs_live_link = None
        self._hs_accounts = None
        self._hs_account_pending = None
        self._hs_switch_stamp = None
        self._hs_menu_play = ()
        self._hs_next_action = None
        self._hs_wake_stop()
        self._hsw_new_pairing()
        getattr(self, "_virtual_server_reset", lambda: None)()
        sl = _sl()
        if paired is None:
            sl.forget(self.settings)
        else:
            if not self._hs_wake_known(paired):
                self.settings.remove(sl.K_WAKE)     # another server's card: not this one's
            sl.save(self.settings, paired)
            self.settings.remove(sl.K_SOURCES)
        self._hs_cache = None
        self._hs_sources_at = self._hs_learn_at = -1e9
        self._update_playlist_btn()
        relay = self._hs_relay
        if relay is not None:
            if paired is None:
                relay.close(wait=False)
                self._hs_relay = None
            else:
                relay.paired = paired
        try:
            self._rec_srv_paired_changed()      # Recordings' LIBRARY (mw_rec_server)
            self._local_srv_paired_changed()    # Local files' (mw_home_library)
        except Exception as e:  # noqa: BLE001 - the list as it was
            log.debug("home server: Recordings not drawn again: %s", e)
        _tell_tv_library(self)

    def _hs_keep_learnt(self, learnt: sl_types.Paired | None) -> None:
        """What the server said of reaching it from away, of what this
        computer may do there and of its name, kept with the pairing
        (core/server_link.learn) - only for the pairing still in place, and
        only when it changed; the relay told. Rights changed on the server
        are this computer's from here on, with no pairing again, and a new
        name is shown wherever the server is named - the pill over the
        picture, its card, Settings (``_hs_rights_changed``)."""
        paired = self._hs_paired()
        sl = _sl()
        if learnt is None or paired is None or not sl.same_pairing(learnt, paired):
            return
        # Its address may have changed since it was asked (_hs_keep_moved).
        learnt = replace(learnt, host=paired.host, port=paired.port)
        rights = (learnt.scopes, learnt.kids) != (paired.scopes, paired.kids)
        renamed = learnt.name != paired.name
        if not rights and not renamed and learnt.away == paired.away:
            return
        sl.save(self.settings, learnt)
        self._hs_cache = None
        if self._hs_relay is not None:
            self._hs_relay.paired = learnt
        if rights:
            getattr(self, "_virtual_server_reset", lambda: None)()
            log.info("home server: what this computer may do there changed (%s%s)",
                     ", ".join(learnt.scopes), ", a child's" if learnt.kids else "")
        if renamed:
            log.info("home server: the server goes by another name now")
        if rights or renamed:
            self._hs_rights_changed(paired, learnt)

    def _hs_keep_moved(self) -> None:
        """The server answered: found at another address at home meanwhile
        (core/server_link.moved: its own pinned key there), the pairing
        keeps that address in place of its own - the same pairing still. A
        home name is kept: it may lead there again."""
        paired = self._hs_paired()
        if paired is None:
            return
        sl = _sl()
        at = sl.moved(paired)
        if at is None or not sl.literal(paired.host):
            return
        now = replace(paired, host=at[0], port=at[1])
        sl.save(self.settings, now)
        self._hs_cache = None
        if self._hs_relay is not None:
            self._hs_relay.paired = now

    def _hs_rights_changed(self, old: sl_types.Paired, new: sl_types.Paired) -> None:
        """The same pairing with other rights, or the server by another
        name. What follows the server goes on under it - a pairing that
        differs is another pairing to every check here, and would end the
        follow -, and what shows a right or the name is drawn again: the
        server's buttons, its card, its recordings, the pill."""
        for name in ("_hs_media_context", "_hs_movie_follow", "_hs_wait_host", "_hs_down"):
            held = getattr(self, name, ())
            if held and held[0] == old:
                setattr(self, name, (new, *held[1:]))
        # What says which account of the server's a channel followed is on:
        # asked of the server by its token, which is the same.
        cache = self._hs_accounts
        if cache and cache[0] and cache[0][0] == old:
            self._hs_accounts = ((new, *cache[0][1:]), *cache[1:])
        link = self._hs_live_link
        if link and link[0] == old:
            self._hs_live_link = (new, *link[1:])
        self._hs_menu_play = ()
        try:
            self._update_playlist_btn()
            live = getattr(self, "_hsw_cur", None)
            if live is not None:
                self._hs_controls_draw(live)
            self._hs_activity_sync()
            if getattr(self, "mode", "") == "rec":
                self._load_categories()
        except Exception as e:  # noqa: BLE001 - drawn again at the next look
            log.debug("home server: not drawn again for the new rights: %s", e)
        _tell_tv_library(self)

    def _hs_kids_here(self) -> bool:
        kids = getattr(self, "_profile_kids", None)
        return bool(callable(kids) and kids())

    # -- the sources the server serves ------------------------------------------------------
    def _hs_served(self) -> set[str]:
        sl = _sl()
        raw = self.settings.value(sl.K_SOURCES, "")
        try:
            ids = json.loads(raw) if isinstance(raw, str) and 0 < len(raw) < 16384 else []
        except ValueError:
            ids = []
        return {str(i) for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()

    def _hs_keep_sources(self, items: list[tuple[str, str]]) -> None:
        sl = _sl()
        self.settings.setValue(sl.K_SOURCES, json.dumps([sid for sid, _n in items[:200]]))
        self._hs_sources_at = time.monotonic()
        if self._hs_activity_rows:
            self._hs_activity_sync()

    def _hs_sources_soon(self, force: bool = False) -> None:
        """The server's sources asked again, off this thread, when what was
        last asked is old (or *force*)."""
        paired = self._hs_paired()
        if paired is None or (not force and time.monotonic() - self._hs_sources_at
                              < SOURCES_KEEP_S):
            return
        sl = _sl()
        self._hs_sources_at = self._hs_learn_at = time.monotonic()

        def done(got: tuple[str, Any]) -> None:
            if got[0] == "ok" and self._hs_paired() == paired:
                srcs, learnt, wake = got[1]
                self._hs_keep_sources(srcs)
                self._hs_keep_learnt(learnt)
                self._hs_wake_keep(paired, wake)
        run_async(self.pool, _try(lambda: (sl.sources(paired), _learnt(paired),
                                           wake_learnt(paired))), done, lambda _m: None)

    def _hs_learn_soon(self, paired: sl_types.Paired) -> None:
        """What this computer may do on the server and its name asked again
        (core/server_link.learn), off this thread, at most every LEARN_S:
        control granted there is this computer's within a minute, not with
        the sources."""
        if time.monotonic() - self._hs_learn_at < LEARN_S:
            return
        self._hs_learn_at = time.monotonic()
        run_async(self.pool, lambda: _learnt(paired), self._hs_keep_learnt, lambda _m: None)

    def _hs_rec_source(self, local: str) -> str:
        """The server's id of this computer's source *local* for what is
        recorded there, "" when it records nothing of it: paired, may record
        there, Record on the server on, and a source it serves - under the
        same id, or, a playlist added on each computer having an id of its
        own on each, the server's of the same account, as watching through
        it finds that (mw_home_activity's ``_hs_account_sources``; not asked
        yet: asked now, and offered once the server answered)."""
        paired = self._hs_paired()
        if (paired is None or not local or not paired.may("record")
                or not _sl().record_here(self.settings)):
            return ""
        self._hs_sources_soon()
        served = self._hs_served()
        known, matches = self._hs_account_sources(local)
        ours = matches & served
        if ours:
            live = self._hs_live_source(local)
            return live if live in ours else local if local in ours else min(ours)
        if local in known:
            return ""                   # another account there under this id
        if local not in served:
            if local == self._conn_source():
                self._hs_check_account(paired)
            return ""
        return local

    def _hs_takes(self, source: str) -> bool:
        """Whether a recording of *source* goes to the server
        (``_hs_rec_source``)."""
        return bool(self._hs_rec_source(source))

    def _hs_rec_id(self, local: str) -> str:
        """The id a recording of *local* is sent to the server under."""
        return self._hs_rec_source(local) or local

    # -- Recordings: the server's (the place's side: mw_rec_server) ------------------------
    def _hs_rec_dress(self, card: Any, it: dict) -> None:
        """A server recording's card: its title, channel, day, length and
        size (its library's header says it is the server's); how far it was
        watched, Watched."""
        import math

        from ..core import rec_view
        from .list_place import line_of
        from .mw_downloads import size_text
        from .mw_place_rec import day_text
        from .series_cards import minutes_text
        key = str(it.get("_key") or "")
        card.title = rec_view.shown_title(str(it.get("name") or card.title))
        card.image = ""
        card.fit = True
        parts = [str(it.get("_channel") or "")]
        start = it.get("_start")
        if isinstance(start, int) and start > 0:
            parts.append(day_text(start))
        pos, dur = self._rp_resume(key)
        try:
            length = float(it.get("_length") or 0) or dur
        except (TypeError, ValueError):
            length = dur
        if length > 0:
            parts.append(minutes_text(max(1, math.ceil(length / 60))))
        parts.append(size_text(it.get("_size")))
        card.line = line_of(parts)
        card.pills = ("seen",) if self._rec_watched().has(key) else ()
        card.progress = pos / dur if pos > 60 and dur > pos else None

    def _hs_relay_for(self, paired: sl_types.Paired) -> Any:
        relay = self._hs_relay
        if relay is None or not relay.running:
            from ..core.server_relay import Relay
            relay = self._hs_relay = Relay(paired)
            self._hs_relay_external = False
        relay.paired = paired
        return relay

    def _hs_hold_relay(self) -> None:
        """The in-app player took a recording of the server: its relay held
        - however long it stays paused - and looked at every HOLD_LOOK_MS."""
        relay = self._hs_relay
        if relay is None:
            return
        relay.hold(True)
        timer = self._hs_hold_timer
        if timer is None:
            timer = self._hs_hold_timer = QTimer(self)
            timer.setInterval(HOLD_LOOK_MS)
            timer.timeout.connect(self._hs_hold_look)
        timer.start()

    def _hs_hold_look(self) -> None:
        """Still loaded in the player, the relay stays held; else let go and
        closed - unless an external player was handed one of its addresses
        or a connection is still open (then it ends by itself, idle)."""
        relay = self._hs_relay
        player = getattr(self, "player", None)
        if (relay is not None and relay.running and player is not None
                and relay.owns(getattr(player, "current_url", None))):
            return
        side = getattr(self, "_sm", None)
        if (relay is not None and relay.running and side is not None
                and relay.owns(getattr(side, "url", None))):
            return                  # a server song beside a video (mw_side_music)
        if self._hs_hold_timer is not None:
            self._hs_hold_timer.stop()
        if relay is None:
            return
        relay.hold(False)
        if not self._hs_relay_external and relay.idle() and not relay.watching():
            relay.close(wait=False)
            self._hs_relay = None

    def _hs_rec_play(self, it: dict, external: bool = False) -> None:
        """A recording of the server played from it, through the relay - as
        the app's own recordings play: its resume point, nothing in History."""
        sl = _sl()
        paired = self._hs_paired()
        rid = str(it.get("_srv") or "")
        if paired is None or not rid:
            return
        title = str(it.get("name") or tr("rec_status_recording"))
        try:
            url = self._hs_relay_for(paired).url(rid, str(it.get("_srv_fmt") or "ts"))
        except OSError as e:
            log.info("home server: no relay for a recording (%s)", e)
            self._set_status(error_words(sl.UNREACHABLE), error=True)
            return
        if external:
            key = str(it.get("_key") or "")
            at = self._ow_ask("recording", key, it) if self._kids_may_play("recording", it) else None
            if at is not None:
                from ..media.players import launch_window
                self._hs_relay_external = True
                launch_window(url, title, self, outside=True, kind="recording", key=key, item=it, at=at)
            return
        self._start_playback(url, title, None, str(it.get("_key") or ""), "recording",
                             record=False)
        self._hs_hold_relay()

    def _hs_cast_refused(self, it: dict | None) -> bool:
        """A recording of the server is not cast: it reaches this computer
        through the relay on loopback, an address no TV can open - said,
        and True (mw_cast's _open_cast_dialog)."""
        it = it or {}
        relay = self._hs_relay
        if not (it.get("_srv") or (relay is not None and any(
                relay.owns(it.get(k)) for k in ("_cast_url", "_url")))):
            return False
        self._show_toast(tr("hs_cast_refused"), 6000)
        return True

    def _hs_rec_menu(self, it: dict, at: Any) -> None:
        paired = self._hs_paired()
        m = QMenu(self)
        m.addAction(tr("common_watch"), lambda: self._hs_rec_play(it))
        key = str(it.get("_key") or "")
        marks = self._rec_watched()
        m.addAction(tr("rec_mark_unwatched" if marks.has(key) else "rec_mark_watched"),
                    lambda: self._rec_toggle_watched({"_path": key}))
        if paired is not None and paired.may("admin"):
            m.addSeparator()
            if it.get("_hidden") is not None:   # an older server hides none
                hide = m.addAction(tr("rec_hide"))
                hide.setCheckable(True)
                hide.setChecked(bool(it["_hidden"]))
                hide.toggled.connect(lambda on: self._hs_rec_hide(it, on))
            m.addAction(tr("hs_rec_delete"), lambda: self._hs_rec_delete(it))
        m.exec(at)

    def _hs_rec_hide(self, it: dict, on: bool) -> None:
        """A recording on the server hidden from its devices, or shown to
        them again (admin)."""
        sl = _sl()
        paired = self._hs_paired()
        rid = str(it.get("_srv") or "")
        if paired is None or not rid or not paired.may("admin"):
            return
        self._rec_srv_send(lambda: sl.hide_recording(paired, rid, on),
                           "rec_hidden" if on else "rec_shown")

    def _hs_rec_delete(self, it: dict) -> None:
        """A recording deleted from the server (admin), asked first."""
        sl = _sl()
        paired = self._hs_paired()
        rid = str(it.get("_srv") or "")
        if paired is None or not rid or not paired.may("admin"):
            return
        title = str(it.get("name") or "")
        if not message_box.confirm(self, tr("hs_rec_delete").rstrip("…."),
                                   tr("hs_rec_delete_q", title=title), danger=True,
                                   default_yes=False):
            return

        def done(got: tuple[str, Any]) -> None:
            if got[0] != "ok":
                message_box.warning(self, tr("hs_title"), error_words(got[1]))
                return
            log.info("home server: a recording deleted on it - %s", for_log(title))
            self._rec_watched().unmark(str(it.get("_key") or ""))
            hub_of(self).note(tr("hs_rec_deleted"))
            self._rec_srv_forget(rid)       # out of its library (mw_rec_server)
        run_async(self.pool, _try(lambda: sl.delete_recording(paired, rid)), done,
                  lambda _m: None)

    # -- recording on the server ------------------------------------------------------------
    def _hs_send(self, job: Callable[[], Any], ok: Callable[[Any], None],
                 here: Callable[[], None] | None, question: str, here_words: str) -> None:
        """*job* on a worker; *ok* with its answer, else why - and, with
        *here*, recording on this computer offered (No the default)."""
        sl = _sl()
        def done(got: tuple[str, Any]) -> None:
            if got[0] == "ok":
                ok(got[1])
                return
            why = error_words(got[1])
            log.info("home server: it did not take a recording (%s)", got[1])
            if here is None:
                message_box.warning(self, tr("hs_title"), why)
                return
            if message_box.confirm(self, tr("hs_title"), tr(question, why=why),
                                   yes=tr(here_words), no=tr("common_cancel"),
                                   default_yes=False):
                here()

        def failed(_msg: str) -> None:
            done(("err", sl.BAD_ANSWER))
        run_async(self.pool, _try(job), done, failed)

    def _hs_connection_ok(self, source: str, here_words: str) -> str:
        """Before something of *source* is scheduled on the server: the
        server records with a connection of its own to the provider, so with
        the account's limit one or not known (core/connections: the person's
        own, else the provider's - mw_connections' ``_conn_cap``) the person
        is asked first, in plain words - Record on the server, on this
        computer (*here_words*), or Cancel - with "Don't show this again"
        (``K_ONE_CONN``, the household's, kept only with Record on the
        server). A known limit with room asks nothing. "server", "here" or
        "" (nothing)."""
        sl = _sl()
        if str(self.settings.value(sl.K_ONE_CONN, "") or "") == "true":
            return "server"
        cap_of = getattr(self, "_conn_cap", None)
        account_of = getattr(self, "_conn_account", None)
        cap: int | None = None
        try:
            if callable(cap_of) and callable(account_of):
                cap = cap_of(account_of(source))
        except Exception as e:  # noqa: BLE001 - not known: asked
            log.debug("home server: the account's limit not read: %s", e)
        if cap is not None and cap > 1:
            return "server"
        before = self.settings.value(sl.K_ONE_CONN, None)
        idx = self._choice_dialog(
            tr("hs_one_conn_title"),
            tr("hs_one_conn_one" if cap == 1 else "hs_one_conn_unknown"),
            [(tr("hs_record"), message_box.PRIMARY), (tr(here_words), message_box.NORMAL),
             (tr("common_cancel"), message_box.NORMAL)],
            dont_ask_setting=sl.K_ONE_CONN)
        if idx != 0:
            # "Don't show this again" means: record on the server unasked.
            if before is None:
                self.settings.remove(sl.K_ONE_CONN)
            else:
                self.settings.setValue(sl.K_ONE_CONN, before)
        return {0: "server", 1: "here"}.get(idx, "") if idx is not None else ""

    def _hs_record_programme(self, ch: dict, title: str, start_ts: float, stop_ts: float,
                             here: Callable[[], None]) -> bool:
        """A programme to come recorded on the server (padded there), when it
        takes the active source's recordings - True: sent (or the person
        cancelled), *here* offered should it not take it. False: record it
        here."""
        local = str(self._rec_source().get("source") or "")
        if ch.get("stream_id") is None or not self._hs_takes(local):
            return False
        source = self._hs_rec_id(local)
        sl = _sl()
        way = self._hs_connection_ok(local, "hs_rec_here_btn")
        if way != "server":
            return way != "here"
        paired = self._hs_paired()
        assert paired is not None
        stream = str(ch["stream_id"])

        def ok(job: Any) -> None:
            hub_of(self).post(tr("hs_rec_scheduled", title=title,
                                 when=format_when(job.start or start_ts)), ms=6000)
        name = str(ch.get("name") or "")
        self._hs_send(lambda: sl.add_job(paired, source, stream, title, int(start_ts),
                                         int(stop_ts), programme=True, channel=name),
                      ok, here, "hs_rec_failed_q", "hs_rec_here_btn")
        return True

    def _hs_schedule(self, it: dict, title: str, start_ts: int, stop_ts: int,
                     here: Callable[[], None]) -> None:
        """The record menu's Schedule on the server: those times, as given."""
        sl = _sl()
        local = str(self._rec_source().get("source") or "")
        source = self._hs_rec_id(local)
        paired = self._hs_paired()
        if paired is None or it.get("stream_id") is None:
            here()
            return
        way = self._hs_connection_ok(local, "hs_rec_here_btn")
        if way != "server":
            if way == "here":
                here()
            return
        stream = str(it["stream_id"])

        def ok(job: Any) -> None:
            hub_of(self).post(tr("hs_rec_scheduled", title=title,
                                 when=format_when(job.start or start_ts)), ms=6000)
        name = str(it.get("name") or "")
        self._hs_send(lambda: sl.add_job(paired, source, stream, title, start_ts, stop_ts,
                                         channel=name),
                      ok, here, "hs_rec_failed_q", "hs_rec_here_btn")

    def _hs_rule(self, kind: str, words: str, ch: dict | None, new_only: bool,
                 here: Callable[[], None], *, try_another: bool | None = None) -> None:
        """A series rule made on the server (record)."""
        sl = _sl()
        from ..core import series_rules
        local = str(self._rec_source().get("source") or "")
        source = self._hs_rec_id(local)
        paired = self._hs_paired()
        if paired is None:
            here()
            return
        way = self._hs_connection_ok(local, "hs_series_here_btn")
        if way != "server":
            if way == "here":
                here()
            return
        stream = series_rules.stream_key(ch) if ch is not None else None
        api_kind = "word" if kind == series_rules.WORD else "title"

        def ok(_rid: Any) -> None:
            self._show_toast(tr("hs_series_added", title=words), 4000)
        name = str((ch or {}).get("name") or "")
        self._hs_send(lambda: sl.add_rule(paired, source, api_kind, words, stream or None,
                                          new_only, channel=name, try_another=try_another),
                      ok, here, "hs_series_failed_q", "hs_series_here_btn")

    # -- Settings > Home server -------------------------------------------------------------
    def _build_home_server_page(self, ctx: Any) -> None:
        """The Home server page (ui/set_services.build_home_server)."""
        sl = _sl()
        from .home_tiles import BAD, OK, WAIT, StatusHead
        from .settings_ui import hbox
        page, d = ctx.pages["home_server"], ctx.dialog
        state: dict[str, Any] = {"busy": False, "reached": None, "found": False}
        hooks = (getattr(ctx, "shared", None) or {}).get("home_server")

        # -- the form to pair with a server, in a window of its own (the
        # page's "Use a server you already have" and Pair again open it)
        found = QComboBox()
        found.setVisible(False)
        found.setAccessibleName(tr("hs_find_row"))
        find_btn = QPushButton(tr("hs_find"))
        find_btn.setAccessibleName(tr("hs_find_row"))
        address = QLineEdit()
        address.setPlaceholderText("192.168.1.20 · nas.local")
        address.setAccessibleName(tr("hs_address"))
        code = QLineEdit()
        code.setPlaceholderText("K7PQM-2XDH9")
        code.setAccessibleName(tr("hs_code"))
        name = QLineEdit(tr("hs_name_default"))
        name.setMaxLength(64)
        name.setAccessibleName(tr("hs_name"))
        pair_btn = QPushButton(tr("hs_pair"), objectName="Primary")
        pair_says = QLabel()
        pair_says.setWordWrap(True)
        from PyQt6.QtCore import Qt
        pair_says.setTextFormat(Qt.TextFormat.PlainText)
        form: dict[str, Any] = {"window": None}

        def open_form() -> None:
            window = form["window"]
            if window is None or sip.isdeleted(window):
                from .home_connect import form_dialog
                window = form_dialog(d, tr("srv_start_use_title"), tr("srv_start_use_text"), [
                    (tr("hs_find_row"), tr("hs_find_hint"), hbox(found, find_btn, stretch=False)),
                    (tr("hs_address"), tr("hs_address_hint"), address),
                    (tr("hs_code"), code_where(), code),
                    (tr("hs_name"), "", name)], pair_btn, pair_says)
                form["window"] = window
            say("")
            # A server on this network found as the window opens: the
            # person asked to connect, so the search is theirs.
            if not address.text().strip() and not state["found"]:
                state["found"] = True
                do_find()
            code.setFocus()
            window.exec()

        # -- the server paired with: how it stands, Pair again and Forget,
        # whether this computer records and watches through it
        c = page.card()
        head = StatusHead()
        again_btn = QPushButton(tr("hs_pair_again"))
        forget_btn = QPushButton(tr("hs_forget"))
        head.add(again_btn)
        head.add(forget_btn)
        server_row = c.widget(head, search=" ".join((tr("hs_title"), tr("hs_pair_again"),
                                                     tr("hs_forget"), "paired server")))
        record = c.toggle(tr("hs_record"), sl.record_here(self.settings), tr("hs_record_hint"))
        record_row = record.parentWidget()
        watch = c.toggle(tr("hs_watch"), sl.watch_here(self.settings), tr("hs_watch_hint"))
        watch_row = watch.parentWidget()
        # Who this profile is on the server (ui/mw_music_viewer.py): its
        # playlists and favorite songs there are theirs - shown where the
        # server shares music with this computer, once it said who.
        from .profiles_ui import ProfileAvatar

        def music(name: str, *args: Any) -> Any:
            # The Music place's side of it; a window without that place
            # has nobody to be there, and the row stays hidden.
            fn = getattr(self, name, None)
            return fn(*args) if callable(fn) else None

        own = getattr(ctx, "own", None)
        who_avatar = ProfileAvatar(None, 24)
        who_avatar.hide()
        who_name = QLabel()
        who_name.setTextFormat(Qt.TextFormat.PlainText)     # a name from the server
        who_btn = QPushButton(tr("hs_viewer_choose"))
        who_btn.clicked.connect(lambda: music("_mu_who_choose"))
        who_row = c.row(tr("hs_viewer_row"), hbox(who_avatar, who_name, who_btn, stretch=False),
                        tr("hs_viewer_intro", name=tr("hs_title")),
                        badge=own() if callable(own) else None)

        # -- its status, and its devices (admin)
        s = page.card(tr("hs_card_status"))
        status = QLabel(tr("hs_status_asking"))
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        status_row = s.widget(status, search="tuners recordings disk")
        wake_btn = QPushButton(tr("hs_wake"))
        wake_row = s.layout_row(hbox(wake_btn), search="wake-on-lan wol")
        from PyQt6.QtWidgets import QVBoxLayout, QWidget
        watching = QWidget()
        column = QVBoxLayout(watching)
        column.setContentsMargins(0, 0, 0, 0)
        watching_row = s.widget(watching, search=tr("srv_watching"))
        dc = page.card(tr("hs_card_devices"))

        def paired_now() -> sl_types.Paired | None:
            return self._hs_paired()

        # The admin's parts - the devices with Revoke…, the server's
        # settings, Send the sync code… (ui/mw_home_admin.py, step 5).
        from .mw_home_admin import AdminCards
        admin = AdminCards(self, page, d, paired_now, dc, lambda: ask_now(),
                           reached=lambda: state["reached"])

        c.shown_if(server_row, lambda: paired_now() is not None)
        c.shown_if(record_row, lambda: (p := paired_now()) is not None and p.may("record"))
        c.shown_if(watch_row, lambda: (p := paired_now()) is not None and p.may("watch"))
        c.shown_if(who_row, lambda: paired_now() is not None and bool(music("_mu_who_known")))
        s.shown_if(status_row, lambda: paired_now() is not None)
        s.shown_if(wake_row, lambda: state["reached"] is False and state.get("wake") is True)
        s.shown_if(watching_row, lambda: state.get("watching") is not None)
        if hooks is not None:
            hooks.paired = lambda: paired_now() is not None
            hooks.connect = open_form

        def alive() -> bool:
            return not sip.isdeleted(page) and not sip.isdeleted(status)

        def scopes_words(p: sl_types.Paired) -> str:
            if p.kids:
                return tr("hs_scope_kids")
            return tr("hs_scope_admin" if p.may("admin") else "hs_scope_record"
                      if p.may("record") else "hs_scope_recordings"
                      if p.may("recordings") else "hs_scope_watch")

        def redraw() -> None:
            p = paired_now()
            if p is not None:
                reached = state["reached"]
                # Paired is not reached: the words say which, not the dot alone.
                head.set_state(OK if reached else WAIT if reached is None else BAD,
                               tr("hs_head_paired" if reached else "hs_head_asking"
                                  if reached is None else "hs_head_away", name=p.name),
                               tr("hs_server_hint", address=p.address, pin=p.pin_text,
                                  scopes=scopes_words(p)) +
                               (" " + tr("srv_pair_control_gives") if p.may("control") else ""))
                if not address.text().strip():
                    address.setText(p.address)
                who = music("_mu_who_viewer")
                who_avatar.set_profile(who)
                who_avatar.setVisible(who is not None)
                who_name.setText(who.name if who is not None else "")
                who_row.hint_label.setText(tr("hs_viewer_intro", name=p.name))
            if hooks is not None:
                hooks.refresh()
            else:
                for card in (c, s, dc):
                    card.refresh()
            admin.refresh()

        def say(text: str, error: bool = False) -> None:
            if sip.isdeleted(pair_says):
                return
            from .theme import P
            pair_says.setText(text)
            pair_says.setStyleSheet(f"color:{P['error' if error else 'muted']}; font-size:12px;")

        # -- Find
        def do_find() -> None:
            find_btn.setEnabled(False)
            say(tr("hs_finding"))
            from ..core import server_find

            def done(got: list) -> None:
                if sip.isdeleted(found):
                    return
                find_btn.setEnabled(True)
                found.clear()
                for f in got:
                    found.addItem(f"{f.name} - {f.address}", f.address)
                found.setVisible(bool(got))
                say(tr("hs_found_n", n=len(got)) if got else tr("hs_found_none"))
                if got:
                    address.setText(got[0].address)

            def failed(_m: str) -> None:
                if not sip.isdeleted(find_btn):
                    find_btn.setEnabled(True)
                    say(tr("hs_found_none"))
            stop = threading.Event()
            page.destroyed.connect(lambda *_a: stop.set())

            def ask() -> list:
                # the other networks at home by unicast too (a network split in
                # VLANs, which a broadcast does not cross): only while Nerd
                # is on, read here off the window's thread.
                from ..core import home_net
                return server_find.search(cancel=stop, unicast=home_net.configured())
            run_async(self.pool, ask, done, failed)

        def found_picked(_i: int) -> None:
            where = found.currentData()
            if isinstance(where, str):
                address.setText(where)

        find_btn.clicked.connect(do_find)
        found.activated.connect(found_picked)

        # -- Pair
        def do_pair() -> None:
            if state["busy"]:
                return
            given_code, where = code.text(), address.text()
            who = name.text().strip() or tr("hs_name_default")
            code.clear()                # the code is a secret for its minutes: not kept
            old = paired_now()
            state["busy"] = True
            pair_btn.setEnabled(False)
            say(tr("hs_pairing"))

            def revoke_old(new: sl_types.Paired) -> None:
                """The device of the pairing before taken away there, where
                it answers - only once the new one is kept, never waited for."""
                if old is None or (old.sid == new.sid and old.device == new.device):
                    return

                def told(got: tuple[str, Any]) -> None:
                    if got[0] != "ok":
                        log.info("home server: the old pairing not taken away there (%s)", got[1])
                run_async(self.pool, _try(lambda: sl.revoke_self(old)), told, lambda _m: None)

            def done(got: tuple[str, Any]) -> None:
                state["busy"] = False
                if got[0] == "ok":
                    new = got[1]
                    self._hs_set(new)
                    # What it says of itself, its sources and its card with it.
                    self._hs_sources_soon(force=True)
                    revoke_old(new)
                if not alive():
                    return
                pair_btn.setEnabled(True)
                if got[0] != "ok":
                    say(error_words(got[1]), error=True)
                    if got[1] in _CODE_KEPT and not sip.isdeleted(code) and not code.text():
                        code.setText(given_code)
                    return
                state["reached"] = True
                say(tr("hs_paired_ok", name=new.name))
                window = form["window"]
                if window is not None and not sip.isdeleted(window) and window.isVisible():
                    window.accept()
                admin.reset()
                show_watching()
                redraw()
                ask_now()
                admin.ask()
                if page.isVisible():
                    timer.start()       # asked on while it stays on screen

            def failed(_m: str) -> None:
                done(("err", sl.BAD_ANSWER))
            run_async(self.pool, _try(lambda: sl.pair(where, given_code, who)), done, failed)

        pair_btn.clicked.connect(do_pair)
        code.returnPressed.connect(do_pair)

        def do_again() -> None:
            open_form()

        def do_forget() -> None:
            p = paired_now()
            if p is None:
                return
            if not message_box.confirm(d, tr("hs_forget_q_title"),
                                       tr("hs_forget_q", name=p.name), danger=True,
                                       default_yes=False, yes=tr("hs_forget")):
                return
            self._hs_set(None)
            timer.stop()                # nothing more to ask
            state["reached"] = None
            admin.reset()
            show_watching()
            redraw()

            def done(got: tuple[str, Any]) -> None:
                if got[0] != "ok" and got[1] != sl.GONE and alive():
                    message_box.information(d, tr("hs_title"),
                                            tr("hs_forgot_offline", name=p.name))
            run_async(self.pool, _try(lambda: sl.revoke_self(p)), done, lambda _m: None)

        again_btn.clicked.connect(do_again)
        forget_btn.clicked.connect(do_forget)

        # -- the status, while the page is on screen
        timer = QTimer(page, objectName="hs_status_timer")
        timer.setInterval(STATUS_EVERY_MS)

        def status_words(st: sl_types.Status, p: sl_types.Paired) -> str:
            from ..core.recording import format_size
            lines = [w for w in (where_words(p),) if w]
            lines.append(tr("hs_status_tuners", used=st.in_use, total=st.total))
            for head, rows in (("hs_status_now", st.now), ("hs_status_next", st.next[:3])):
                for title, channel, _state, start, private in rows:
                    what = tr("hs_status_private") if private else (title or channel)
                    if head == "hs_status_next" and start:
                        what += " · " + format_when(start, "ddd HH:mm")
                    lines.append(tr(head, what=what))
            if st.free is not None and st.disk_total:
                lines.append(tr("hs_status_disk", free=format_size(st.free),
                                total=format_size(st.disk_total)))
            return "\n".join(lines)

        def join(p: sl_types.Paired, ch: sl_types.Watching) -> None:
            def current() -> bool:
                return (alive() and page.isVisible() and (ch.media or watch.isChecked())
                        and ch in state.get("active", ()))
            self._hs_join_channel(p, ch, current, d.accept)

        def show_watching(st: sl_types.Status | None = None) -> None:
            p = paired_now()
            active = tuple(ch for ch in st.channels if ch.private or ch.viewers or ch.shared) \
                if st is not None and self._hs_activity_allowed(p) else ()
            joinable = tuple(self._hs_can_join(p, ch, watch=watch.isChecked()) for ch in active)
            state["status"] = st if active else None
            key = (p, active, joinable) if active else None
            if key == state.get("watching"):
                return
            state.update(watching=key, active=active)
            while column.count():
                old = column.takeAt(0).widget()
                old.hide()
                old.deleteLater()
            if active:
                heading = QLabel(tr("srv_watching"))
                heading.setTextFormat(Qt.TextFormat.PlainText)
                column.addWidget(heading)
            for ch, can_join in zip(active, joinable, strict=True):
                line = QLabel(watching_words(ch))
                line.setTextFormat(Qt.TextFormat.PlainText)
                line.setWordWrap(True)
                if can_join and ch.name:
                    button = QPushButton(tr("together_join"))
                    button.setAccessibleName(tr("hsw_join", channel=ch.name))
                    button.clicked.connect(lambda _checked, ch=ch: join(p, ch))
                    row = QWidget()
                    layout = hbox(line, button, stretch=False)
                    layout.setContentsMargins(0, 0, 0, 0)
                    layout.setStretch(0, 1)
                    row.setLayout(layout)
                    column.addWidget(row)
                else:
                    column.addWidget(line)
            s.refresh()

        watch.toggled.connect(lambda _on: show_watching(state.get("status")))

        def ask_now() -> None:
            p = paired_now()
            if p is None or state.get("asking"):
                return
            state["asking"] = True

            def work() -> tuple[Any, ...]:
                st = sl.watching(p)
                try:
                    devs = sl.devices(p) if p.may("admin") else None
                except sl.LinkError as e:
                    if e.code != sl.SCOPE:
                        raise
                    devs = None         # no longer this computer's to list: learnt below
                try:
                    srcs = sl.sources(p)
                except sl.LinkError:
                    srcs = None
                asks = None
                if devs is not None:
                    from ..core import server_admin
                    try:
                        asks = server_admin.web_asks(p)
                    except sl.LinkError:
                        asks = None
                return st, devs, srcs, _learnt(p), wake_learnt(p), asks

            def done(got: tuple[str, Any]) -> None:
                state["asking"] = False
                if not alive() or paired_now() != p:
                    return
                if got[0] != "ok":
                    show_watching()
                    if state.get("waking"):
                        return          # the wake-up's own words stand meanwhile
                    status.setText(unreachable_words(p, got[1]))
                    if state["reached"] is not False:
                        state["reached"] = False
                        redraw()
                    else:
                        s.refresh()
                    return
                if state["reached"] is not True:
                    state["reached"] = True
                    redraw()
                    if admin.now is None:
                        admin.ask()     # it did not answer as the page was shown
                st, devs, srcs, learnt, wake, asks = got[1]
                self._hs_keep_learnt(learnt)
                self._hs_wake_keep(p, wake)
                now = paired_now() or p
                if now != p or now.name != p.name:
                    redraw()            # what this computer may do there, or its name
                status.setText(status_words(st, now))
                if srcs is not None:
                    self._hs_keep_sources(srcs)
                if page.isVisible():
                    show_watching(st)
                if devs is not None and now.may("admin"):
                    admin.devices_in(devs, now)
                    admin.web_asks_in(asks)

            def failed(_m: str) -> None:
                state["asking"] = False
                if alive() and paired_now() == p:
                    show_watching()
                    status.setText(error_words(sl.BAD_ANSWER))
            run_async(self.pool, _try(work), done, failed)

        timer.timeout.connect(ask_now)

        def unreachable_words(p: sl_types.Paired, code: str) -> str:
            """The error's words, and where it does not answer whether this
            computer can wake it."""
            words = error_words(code)
            state["wake"] = code == sl.UNREACHABLE and self._hs_wake_known(p)
            if code == sl.UNREACHABLE:
                words += "\n" + tr("hs_wake_can" if state["wake"] else "hs_wake_cannot")
            return words

        def do_wake() -> None:
            p = paired_now()
            if p is None or state.get("waking"):
                return
            state["waking"] = True
            wake_btn.setEnabled(False)
            status.setText(tr("hs_waking", name=p.name))

            def woke(outcome: str) -> None:
                state["waking"] = False
                if not alive() or sip.isdeleted(wake_btn):
                    return
                wake_btn.setEnabled(True)
                words = wake_words(outcome, p.name)
                if words:
                    status.setText(words)
                if outcome == "awake" and paired_now() == p:
                    ask_now()
            self._hs_wake(p, woke)

        wake_btn.clicked.connect(do_wake)

        def who_told() -> None:
            if alive():
                redraw()

        def shown() -> None:
            redraw()
            if paired_now() is not None:
                music("_mu_who_wanted", who_told)
                ask_now()
                admin.ask()             # once as shown: never under the person's edits
                timer.start()

        def hidden() -> None:
            timer.stop()
            music("_mu_who_wanted", None)
            show_watching()

        _HsShown(page, shown, hidden)
        if page.isVisible():
            shown()                     # built while on screen: its Show came before
        else:
            redraw()

        def commit(put: Callable[[str, str], None], _changed: set, _final: bool) -> None:
            want = "true" if record.isChecked() else "false"
            if want != ("true" if sl.record_here(self.settings) else "false"):
                put(sl.K_RECORD, want)
            want = "true" if watch.isChecked() else "false"
            if want != ("true" if sl.watch_here(self.settings) else "false"):
                put(sl.K_WATCH, want)
        ctx.page_commits["home_server"] = commit
