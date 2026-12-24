"""ListenBrainz in the window: the songs the player plays told to the
person's own account (providers/listenbrainz.py makes the requests, on a
thread of its own), and its card on Settings > Integrations.

It only watches: off by default, and while it is off - or the profile has no
token - every hook returns at once. A song is told as it starts
(``playing_now``) and once it has played for half its length or four
minutes (a ``single`` listen), its time counted only while it plays - not
paused, not after it stopped. Only music with an artist and a title its own
tags or the home server name; never a channel, a film, an episode, a station
or a podcast. Nothing for a playback that is private - asked of that very
playback (core/privacy.playback_private) as each listen is queued and again
as it is sent - and nothing while offline mode is on; a playback found
private or offline once sends nothing more, whatever comes after.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QLabel, QLineEdit, QPushButton

from ..core.log import log, register_secrets
from ..core.workers import run_async
from ..i18n import tr
from .settings_ui import hbox
from .theme import P

if TYPE_CHECKING:
    from ..providers import listenbrainz as lb

#: How often the time played is counted while a song plays, and the most one
#: count adds (a window that did not run for longer counts no more).
LB_TICK_MS = 5000
LB_MOST_S = 10.0

#: Check token's answer in the person's words, by providers/listenbrainz's reason.

def _lb() -> Any:
    """providers/listenbrainz, loaded the first time it is needed."""
    from ..providers import listenbrainz
    return listenbrainz

def _said(why: Any) -> str:
    lb = _lb()
    return {lb.TOKEN: "lb_token_bad", lb.BUSY: "lb_busy", lb.NETWORK: "lb_unreachable",
            lb.OFFLINE: "lb_offline", lb.ANSWER: "lb_answer"}.get(why, "lb_answer")


class _ListenBrainzMixin:
    _lb_listening: lb.Listening | None = None
    _lb_timer: QTimer | None = None
    _lb_sender: lb.Sender | None = None
    _lb_gen = 0
    #: The song music beside a video plays (ui/mw_side_music.py), its own.
    _lb_side_listening: lb.Listening | None = None
    _lb_side_gen = 0
    _lb_side_paused_was = False
    #: The listen of a song going back from beside a video to the player
    #: (`_lb_side_away`), for the player's start of that very song.
    _lb_coming_back: lb.Listening | None = None
    #: The clock the time played is counted by (a test's own).
    _lb_clock = staticmethod(time.monotonic)

    # -- the settings -----------------------------------------------------------------------------

    def _lb_token(self) -> str:
        token = _lb().clean_token(self.settings.value(_lb().TOKEN_KEY, "") or "")
        if token:
            register_secrets(token)
        return token

    def _lb_on(self) -> bool:
        return (str(self.settings.value(_lb().ON_KEY, "false")).lower() == "true"
                and bool(self._lb_token()))

    # -- the player's hooks -----------------------------------------------------------------------
    # Two songs may be followed at once: the player's (*side* False) and the
    # one music beside a video plays (*side*, ui/mw_side_music.py).

    def _lb_now(self, side: bool = False) -> Any:
        return self._lb_side_listening if side else self._lb_listening

    def _lb_put(self, side: bool, listening: Any) -> None:
        if side:
            self._lb_side_listening = listening
        else:
            self._lb_listening = listening

    def _lb_bump(self, side: bool) -> int:
        if side:
            self._lb_side_gen += 1
            return self._lb_side_gen
        self._lb_gen += 1
        return self._lb_gen

    def _lb_started(self, key: Any, title: str, item: Any, kind: str,
                    catchup: bool = False, side: bool = False) -> None:
        """The playback path: something began to play (*side*: a song beside
        a video)."""
        try:
            self._lb_end(side=side)
            gen = self._lb_bump(side)
            back = None
            if not side:
                back, self._lb_coming_back = self._lb_coming_back, None
            if catchup or not self._lb_on():
                return
            what = _lb().what_plays(kind, key, item)
            if what is None or not _lb().allowed(kind, key):
                return
            if back is not None and back.key == str(key):
                # The song beside a video back in the player: its listen goes
                # on - the time played and whether it was told kept.
                self._lb_listening = back
                self._lb_timer_sync()
                if back.track is None:
                    self._lb_learn(what, gen, False)
                return
            now = self._lb_clock()
            self._lb_put(side, _lb().Listening(kind, str(key), time.time(), now))
            self._lb_timer_sync()
            self._lb_learn(what, gen, side)
        except Exception as e:
            log.debug("ListenBrainz: start slipped: %s", type(e).__name__)

    def _lb_learn(self, what: Any, gen: int, side: bool) -> None:
        if isinstance(what, _lb().Track):
            self._lb_known(gen, what, side)
        else:
            run_async(self.pool, _lb().file_track,
                      lambda t, g=gen, s=side: self._lb_known(g, t, s), None, what)

    def _lb_side_song(self, key: Any, item: Any, carry: bool = False) -> None:
        """Music beside a video began a song - or, *carry*, the song the player
        played goes on there: its listen goes with it, the time played and
        whether it was told kept, so moving it costs it nothing."""
        cur = self._lb_listening
        if carry and cur is not None and cur.key == str(key):
            self._lb_end(side=True)
            gen = self._lb_bump(True)
            self._lb_side_listening, self._lb_listening = cur, None
            self._lb_side_paused_was = False
            if cur.track is None:       # its tags still being read for the player
                what = _lb().what_plays(cur.kind, key, item)
                if what is not None:
                    self._lb_learn(what, gen, True)
            self._lb_timer_sync()
            return
        self._lb_side_paused_was = False
        self._lb_started(key, "", item, "local", side=True)

    def _lb_side_away(self) -> None:
        """(mw_side_music) The song beside the video goes back to the player:
        its listen, counted to now, taken from the side - nothing of it ended
        or told - for the player's start of that song to take up
        (`_lb_started`); any other start lets it go (`_lb_coming_back`)."""
        cur = self._lb_side_listening
        if cur is not None:
            self._lb_count(True)
        self._lb_side_listening = None
        self._lb_bump(True)
        self._lb_side_paused_was = False
        self._lb_coming_back = cur
        self._lb_timer_sync()

    def _lb_side_paused(self, paused: bool) -> None:
        """Music beside a video paused or went on (its 1 s look)."""
        if bool(paused) != self._lb_side_paused_was:
            self._lb_side_paused_was = bool(paused)
            self._lb_paused(paused, side=True)

    def _lb_known(self, gen: int, track: Any, side: bool = False) -> None:
        """What the song is, once its tags are read: told as playing now."""
        cur = self._lb_now(side)
        if gen != (self._lb_side_gen if side else self._lb_gen) or cur is None \
                or cur.track is not None:
            return
        if not isinstance(track, _lb().Track):
            self._lb_end(side=side)    # no artist or title of its own: not told
            return
        cur.track = track
        self._lb_send(_lb().PLAYING_NOW, side)
        self._lb_check(side)

    def _lb_paused(self, paused: bool, side: bool = False) -> None:
        cur = self._lb_now(side)
        if cur is not None:
            try:
                cur.pause(self._lb_clock(), bool(paused), LB_MOST_S)
                self._lb_check(side)
            except Exception as e:
                log.debug("ListenBrainz: pause slipped: %s", type(e).__name__)

    def _lb_end(self, *_a: Any, side: bool = False) -> None:
        """Stopped, played to its end, failed, or another began: this song's
        last seconds counted, then nothing more of it."""
        try:
            self._lb_count(side)
        finally:
            self._lb_put(side, None)
            self._lb_timer_sync()

    def _lb_tick(self) -> None:
        for side in (False, True):
            self._lb_count(side)

    def _lb_count(self, side: bool) -> None:
        cur = self._lb_now(side)
        if cur is not None:
            try:
                cur.count(self._lb_clock(), LB_MOST_S)
                self._lb_check(side)
            except Exception as e:
                log.debug("ListenBrainz: count slipped: %s", type(e).__name__)

    def _lb_check(self, side: bool = False) -> None:
        cur = self._lb_now(side)
        if cur is None:
            return
        if not _lb().allowed(cur.kind, cur.key):
            cur.held = True
        if cur.due():
            cur.sent = True
            self._lb_send(_lb().SINGLE, side)
        if cur.sent or cur.held:
            self._lb_timer_sync()

    def _lb_send(self, listen_type: str, side: bool = False) -> None:
        cur = self._lb_now(side)
        if cur is None or cur.track is None or cur.held:
            return
        if not _lb().allowed(cur.kind, cur.key):
            cur.held = True
            return
        token = self._lb_token() if self._lb_on() else ""
        if not token:
            return
        if self._lb_sender is None:
            self._lb_sender = _lb().Sender()
        when = int(cur.started_at) if listen_type == _lb().SINGLE else None
        self._lb_sender.put(_lb().Job(token, listen_type, cur.track, cur.kind, cur.key, when))

    def _lb_timer_sync(self) -> None:
        """The count's timer runs while a song is still to be told."""
        wanted = any(c is not None and not c.sent and not c.held
                     for c in (self._lb_listening, self._lb_side_listening))
        self._lb_timer_on(wanted)

    def _lb_timer_on(self, on: bool) -> None:
        if not on:
            if self._lb_timer is not None:
                self._lb_timer.stop()
            return
        if self._lb_timer is None:
            self._lb_timer = QTimer(self)
            self._lb_timer.setInterval(LB_TICK_MS)
            self._lb_timer.timeout.connect(self._lb_tick)
        if not self._lb_timer.isActive():
            self._lb_timer.start()

    # -- Settings > Integrations ------------------------------------------------------------------

    def _build_listenbrainz_card(self, page: Any, ctx: Any):
        """The card: the switch, the token with Check token, what is sent.
        Returns its commit(put): what the card holds, written as Settings
        writes it (only what changed, never another profile's)."""
        win = self
        stored = _lb().clean_token(win.settings.value(_lb().TOKEN_KEY, "") or "")
        if stored:
            register_secrets(stored)
        c = page.card("ListenBrainz")
        box = c.toggle(tr("lb_send"),
                       str(win.settings.value(_lb().ON_KEY, "false")).lower() == "true",
                       tr("lb_send_hint"), badge=ctx.own())
        field = QLineEdit(stored)
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setMaxLength(_lb().TOKEN_MAX)
        check = QPushButton(tr("lb_check"))
        c.row(tr("lb_token"), hbox(field, check, stretch=False), tr("lb_token_hint"),
              stretch_control=True, search="listenbrainz scrobble token")
        status = QLabel()
        status.setTextFormat(Qt.TextFormat.PlainText)      # a user name from outside
        status.setWordWrap(True)
        c.shown_if(c.widget(status), lambda: bool(status.text()))
        c.note(tr("lb_note"))
        checked: dict[str, str] = {}
        stored_user = str(win.settings.value(_lb().USER_KEY, "") or "")
        if stored and stored_user:
            checked[stored] = stored_user
            status.setText(tr("lb_token_ok", user=stored_user))
            status.setStyleSheet(f"color:{P['muted']}; font-size:12px;")

        def say(text: str, colour: str, bold: bool = False) -> None:
            if sip.isdeleted(status):           # an answer after the window went
                return
            status.setText(text)
            status.setStyleSheet(f"color:{colour}; font-size:12px;"
                                 + (" font-weight:600;" if bold else ""))
            c.refresh()

        def ask(token: str) -> tuple[str, str]:
            try:
                return _lb().Client().validate(token), ""
            except _lb().ListenBrainzError as e:
                return "", e.reason

        def answered(result: Any, token: str) -> None:
            user, why = result if isinstance(result, tuple) else ("", _lb().ANSWER)
            if user:
                checked[token] = user
                say(tr("lb_token_ok", user=user), P["accent"], bold=True)
                if ctx.soon is not None:
                    ctx.soon()
            else:
                say(tr(_said(why)), P["error"])

        def check_token() -> None:
            token = _lb().clean_token(field.text())
            if not token:
                say(tr("lb_token_empty"), P["error"])
                return
            register_secrets(token)
            say(tr("tmdb_checking"), P["muted"])
            run_async(win.pool, ask, lambda r, t=token: answered(r, t),
                      lambda _m: say(tr("lb_answer"), P["error"]), token)

        check.clicked.connect(check_token)
        field.textEdited.connect(lambda _t: say("", P["muted"]))

        ctx.shown.add(box, lambda: str(win.settings.value(_lb().ON_KEY, "false")).lower() == "true",
                      _lb().ON_KEY)
        ctx.shown.add(field, lambda: _lb().clean_token(win.settings.value(_lb().TOKEN_KEY, "") or ""),
                      _lb().TOKEN_KEY)

        def commit(put) -> None:
            on = "true" if box.isChecked() else "false"
            if on != str(win.settings.value(_lb().ON_KEY, "false")).lower():
                put(_lb().ON_KEY, on)
            token = _lb().clean_token(field.text())
            if token != _lb().clean_token(win.settings.value(_lb().TOKEN_KEY, "") or ""):
                put(_lb().TOKEN_KEY, token)
            user = checked.get(token, "") if token else ""
            if user != str(win.settings.value(_lb().USER_KEY, "") or ""):
                put(_lb().USER_KEY, user)
        return commit
