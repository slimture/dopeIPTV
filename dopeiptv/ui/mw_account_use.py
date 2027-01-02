"""The account seems to be playing somewhere else (MainWindow mixin): what
the playback path meets - a stream cut off, one that will not start, a
stall - handed to core/account_use.py, the account asked once about it, and
the message put over the picture (media/account_notice.py): the card while
there is none, the strip while it runs. The card stands in the place of the
plain sentence of why nothing plays, never beside it.

It only watches. How a stream is opened, read, opened again or ended does not
depend on it; the playback path's hooks go through ``tell``, which never
raises. The one thing asked of the provider is the account's own answer (the
login's request, ``account_info``): off the window's thread, at most once a
minute, never a stream, and an answer that comes once something else plays is
dropped. No title is in the message, nor in a log line of it.

Not for what the home server plays here (its connections, and it says so
itself), a box or a media server, a file, a station, or while offline."""
from __future__ import annotations

from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core.account_use import OWN, AccountUse, Answer, Verdict
from ..core.connections import kinds_of
from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from ..media.account_notice import CARD, STRIP

KINDS = ("live", "movie", "vod", "episode")
#: The sources that have an account, or may have one behind them.
SOURCES = ("xtream", "m3u", "stalker")
#: Looked at this often while something plays, and otherwise.
TICK_MS, IDLE_TICK_MS = 1000, 10_000
#: A drop counts once this much had played.
PLAYED_S = 2.0


def tell(win: Any, what: str, *args: Any) -> bool:
    """The playback path's way in: *win*'s ``_acct_<what>``, True only when
    that says so. Whatever goes wrong there stays there."""
    fn = getattr(win, "_acct_" + what, None)
    if not callable(fn):
        return False
    try:
        return fn(*args) is True
    except Exception:
        log.debug("account use: %s failed", what, exc_info=True)
        return False


def _around(key: str, *names: str) -> list[str]:
    """What stands before, between and after the values in *key*'s words."""
    return tr(key, **dict.fromkeys(names, "\0")).split("\0")


def _is(text: str, key: str, *names: str) -> bool:
    parts = _around(key, *names)
    return text.startswith(parts[0]) and text.endswith(parts[-1])


def refusal(text: str) -> bool:
    """Whether *text*, why a stream did not play, is the provider's no - or
    that every connection is in use."""
    return (_is(text, "diag_forbidden", "code") or _is(text, "diag_blocked", "code")
            or _is(text, "diag_conn_limit", "active", "maxc"))


def replaceable(text: str) -> bool:
    """Whether the card says it in the place of *text*: a refusal, a drop or
    trouble that may pass - never a sentence that knows better (an account
    that ended, a channel that is not there or cannot be shown)."""
    from ..providers.diagnostics import may_come_back
    return refusal(text) or text == tr("status_stream_dropped") or may_come_back(text)


class _AccountUseMixin:
    _au: AccountUse | None = None
    _au_timer: QTimer | None = None
    _au_gen = 0                     # what a person started, or Stop
    _au_key: object = None
    _au_keep: object = None         # started again by "Continue here"
    _au_away = False                # answered: not again for this play
    _au_up: tuple[str, str] | None = None       # the message's words
    _au_said = ""                   # the plain sentence it stands for
    _au_via_server = False
    _au_running = False             # the picture runs
    _au_at = 0.0
    _au_moves = 0
    _au_still = 0
    _au_steady = 0
    _au_buffer: tuple[int, int, int, int] = (0, 0, 0, 0)

    def _acct(self) -> AccountUse:
        if self._au is None:
            self._au = AccountUse()
            player = getattr(self, "player", None)
            if player is not None:
                player.account_answered.connect(self._acct_answer)
            self._au_timer = QTimer(self)
            self._au_timer.timeout.connect(lambda: tell(self, "tick"))
            self._au_timer.start(IDLE_TICK_MS)
        return self._au

    # -- whose it is ---------------------------------------------------------------

    def _acct_covers(self) -> bool:
        """Whether what plays is a source's own stream, over a connection of
        this computer's own."""
        lp = getattr(self, "_last_playback", None) or {}
        if (lp.get("kind") not in KINDS or not lp.get("own_buffer", True)
                or getattr(self, "_playing_catchup", False) or self._au_via_server
                or getattr(self, "_hsw_cur", None) is not None or self._offline()):
            return False
        store = getattr(self, "playlist_store", None)
        pl = store.get(self._conn_player_source()) if store is not None else None
        kind = (pl or {}).get("kind") or "xtream"
        if not pl or kind not in SOURCES:
            return False
        if kind == "m3u":
            from ..core.nerd import is_lan_url
            return not is_lan_url(str(lp.get("url") or ""))
        return True

    def _acct_others(self, account: str) -> tuple[str, ...]:
        """What the app's own connections to *account* are for, this
        stream's left out - also while a recording reads its buffer."""
        from ..core.connections import on_accounts
        dvr = getattr(self.player, "_dvr", None)
        here = str(getattr(dvr, "url", "") or "") if dvr is not None else ""
        uses = [u for u in self._conn_uses(free_player=True)
                if not (u.kind == "buffer" and here and u.url == here)]
        source = self._conn_player_source()
        return (*kinds_of(on_accounts(uses, self._conn_accounts()), account),
                *(["server"] * self._conn_served(source, wait=False)))

    # -- the playback path's hooks -----------------------------------------------------

    def _acct_login(self, pl: dict | None, answer: Any) -> None:
        """A source logged in (*answer*: its own, no request of ours)."""
        source = str((pl or {}).get("id") or "")
        if not source or not isinstance(answer, dict):
            return
        account = self._conn_account(source)
        self._acct().login(account, Answer.of(answer.get("user_info")),
                           self._conn_own_now(source))

    def _acct_begin(self, reconnect: bool = False) -> None:
        """Something starts here: a person's doing, or the app's own try to
        go on with it (*reconnect*)."""
        au = self._acct()
        lp = getattr(self, "_last_playback", None) or {}
        ready = getattr(self, "_hsw_file_ready", ())
        self._au_via_server = bool(ready and ready[3])
        if self._au_running:
            au.holding()
        self._au_running, self._au_moves, self._au_still = False, 0, 0
        if self._au_timer is not None:
            self._au_timer.start(TICK_MS)
        if reconnect and lp.get("key") == self._au_key:
            self._acct_refresh()
            return
        self._au_gen += 1
        self._au_key, self._au_steady = lp.get("key"), 0
        self._au_away = self._au_keep is not None and self._au_keep == self._au_key
        self._au_keep, self._au_said = None, ""
        self._acct_hide()
        account = self._conn_account(self._conn_player_source())
        if self._acct_others(account):
            au.holding()
        au.begin(account)

    def _acct_stopped(self) -> None:
        self._au_gen += 1
        self._au_key, self._au_keep, self._au_away, self._au_said = None, None, False, ""
        if self._au_running and self._au is not None:
            self._au.holding()
        self._au_running = False
        self._acct_hide()

    def _acct_ended(self) -> None:
        """The stream ended by itself while it played (not a title's end)."""
        if self._acct_covers():
            dvr = getattr(self.player, "_dvr", None)
            self._acct_read_buffer()
            # The buffer gave up on it: its drops are counted already.
            self._acct_lost(cut=dvr is None and self.player.playback_position() >= PLAYED_S)

    def _acct_dropped(self) -> None:
        """A title broke off in the middle."""
        if self._acct_covers():
            self._acct_lost(cut=True)

    def _acct_failed(self) -> None:
        """The player says it does not play."""
        if not self._acct_covers():
            return
        p = self.player
        dvr = getattr(p, "_dvr", None)
        self._acct_read_buffer()
        self._acct_lost(cut=(dvr is None and getattr(p, "_frame_told", False) is True
                             and p.playback_position() >= PLAYED_S),
                        refused=bool(getattr(dvr, "refused", None)))

    def _acct_stall(self) -> None:
        if self._acct_covers():
            self._acct().stall()
            self._acct_judge()

    def _acct_why(self, text: str) -> None:
        """*text*, why it does not play, is about to be said."""
        if self._acct_covers() and replaceable(text):
            self._acct().failed(refused=refusal(text), final=True)
            self._acct_judge()

    def _acct_instead(self, text: str, notice: bool = False) -> bool:
        """Whether the card is said in the place of *text*."""
        self._au_running = False
        if notice or not self._acct_covers() or not replaceable(text):
            self._au_said = ""
            self._acct_hide()
            return False
        self._au_said = text
        if self._au_up is None:
            return False
        self._acct_refresh()
        self._acct_unsay()
        return True

    # -- what comes of it ----------------------------------------------------------------

    def _acct_lost(self, cut: bool, refused: bool = False) -> None:
        self._au_running, self._au_moves, self._au_steady = False, 0, 0
        au = self._acct()
        if cut:
            au.cut()
        else:
            au.failed(refused)
        self._acct_judge()

    def _acct_read_buffer(self) -> bool:
        """The rewind buffer's own drops and failed tries since the last
        look: whether there were any."""
        dvr = getattr(self.player, "_dvr", None)
        now = getattr(dvr, "interruptions", None) if dvr is not None else None
        if now is None:
            self._au_buffer = (0, 0, 0, 0)
            return False
        was = self._au_buffer if self._au_buffer[0] == now[0] else (now[0], 0, 0, 0)
        self._au_buffer = now
        cuts, fails, quiet = now[1] - was[1], now[2] - was[2], now[3] - was[3]
        for _ in range(cuts):
            self._acct().cut()
        for _ in range(fails):
            self._acct().failed(bool(getattr(dvr, "refused", None)))
        if quiet:                   # a lost network, as likely: a stall, no cut
            self._acct().stall()
        return cuts + fails + quiet > 0

    def _acct_judge(self) -> None:
        if self._au_away:
            return
        self._acct_ask()
        source = self._conn_player_source()
        account = self._conn_account(source)
        others = self._acct_others(account)
        p = self.player
        dvr = getattr(p, "_dvr", None)
        playing = bool(getattr(p, "current_url", None)) or bool(getattr(dvr, "streaming", False))
        found = self._acct().verdict(len(others), playing, self._conn_cap(account))
        if found is None:
            return
        words = self._acct_words(found, others)
        if words != self._au_up:
            log.info("account use: %s", "the app's own connections take it up"
                     if found.what == OWN else "it seems to play somewhere else too")
        self._au_up = words
        self._acct_refresh()
        if not self._au_running:
            self._acct_unsay()

    def _acct_words(self, found: Verdict, others: tuple[str, ...]) -> tuple[str, str]:
        if found.what == OWN:
            return (tr("conn_count_own", own=len(others), max=found.limit),
                    f"{tr('conn_used_by', who=self._conn_who(others))} {tr('acct_own_full')}")
        if found.limit is None:
            return tr("acct_title"), tr("acct_body_unknown")
        if found.limit == 1:
            return tr("acct_title"), tr("acct_body_one")
        return tr("acct_title"), tr("acct_body_many", n=found.limit)

    def _acct_ask(self) -> None:
        """The account asked what it has in use - only of the source in use,
        whose client is at hand, and not of a playlist, which has none."""
        source = self._conn_player_source()
        client = getattr(self, "client", None)
        pl = self.playlist_store.get(source) or {}
        if (self._conn_account(source) != self._conn_account(self._conn_source())
                or (pl.get("kind") or "xtream") == "m3u"
                or not callable(getattr(client, "account_info", None))
                or not self._acct().may_ask()):
            return
        gen = self._au_gen

        def done(info: Any) -> None:
            if sip.isdeleted(self) or gen != self._au_gen or client is not self.client:
                return                          # something else plays by now
            ui = info.get("user_info") if isinstance(info, dict) else None
            self._acct().answered(Answer.of(ui))
            if self._acct_covers():
                self._acct_judge()

        run_async(self.pool, client.account_info, lambda info: tell_back(done, info),
                  lambda _e: None)

    # -- on the picture ---------------------------------------------------------------------

    def _acct_refresh(self) -> None:
        """The message as things are now: its form, its place."""
        if self._au_up is None or self.player is None:
            return
        bar = getattr(self, "_tv_info", None)
        self.player.show_account_notice(
            STRIP if self._au_running else CARD, *self._au_up, tv=bool(getattr(self, "_tv_on", False)),
            over=bar if bar is not None and not sip.isdeleted(bar) else None)

    def _acct_unsay(self) -> None:
        """The plain sentence taken down: the card says it."""
        self.stream_error.hide()
        lp = getattr(self, "_last_playback", None) or {}
        if self._au_said:
            self.player.set_overlay_info(self._shown_title(
                str(lp.get("title") or ""), str(lp.get("kind") or ""), lp.get("item")))

    def _acct_hide(self) -> None:
        self._au_up = None
        if getattr(self, "player", None) is not None:
            self.player.hide_account_notice()

    def _acct_tick(self) -> None:
        au, p = self._acct(), getattr(self, "player", None)
        if p is None:
            return
        source = self._conn_player_source()
        if self._acct_others(self._conn_account(source)):
            au.holding()
        if (self._au_key is None or getattr(self, "_reconnect_off", False)
                or not getattr(self, "_playing_group", None)):
            self._au_running = False
            self._acct_hide()
            if self._au_timer is not None:
                self._au_timer.setInterval(IDLE_TICK_MS)
            return
        self._acct_watch(p)
        if self._au_running:
            au.holding()
        if not self._acct_covers():
            self._acct_hide()
            return
        if self._acct_read_buffer():
            self._au_steady = 0
            self._acct_judge()
        if self._au_up is not None and au.steady(self._au_steady):
            log.info("account use: the picture has run steadily - over")
            self._acct_hide()
        elif self._au_steady:
            au.steady(self._au_steady)
        self._acct_refresh()

    def _acct_watch(self, p: Any) -> None:
        """Whether the picture runs, from its position a second ago: two
        steps to begin with, three without one - unless paused - to end."""
        at = p.playback_position() if getattr(p, "current_url", None) else self._au_at
        moved, self._au_at = at != self._au_at, at
        if getattr(p, "_frame_told", False) is True and moved:
            self._au_moves, self._au_still = self._au_moves + 1, 0
            if self._au_moves >= 2:
                self._au_running = True
                self._au_steady += 1
        elif not getattr(p, "_paused", False):
            self._au_still += 1
            self._au_moves = 0
            if self._au_still >= 3:
                self._au_running, self._au_steady = False, 0

    # -- the answer -------------------------------------------------------------------------

    def _acct_answer(self, go_on: bool) -> None:
        """"Continue here": the message goes and stays away for this play;
        what the app does by itself goes on, and where it had given up it is
        tried once more, as Play does. "Stop here" is the Stop button."""
        said, running = self._au_said, self._au_running
        self._au_away = True
        self._acct_hide()
        if not go_on:
            if self._stoppable():
                self._rec_let_go()
            if getattr(self, "_tv_on", False):
                self._tv_stop()
            elif self._stoppable():
                self.player.stop_btn.click()
            return
        if running or not said:
            return
        if self._acct_given_up():
            self._au_keep = self._au_key
            self._resume_last()
        else:
            self._show_stream_error(said)       # it waits for its next try

    def _acct_given_up(self) -> bool:
        """Nothing is on its way: no try is waited for."""
        if self.player.current_url and not self.player.at_drop():
            return False
        if self._title_waits() is not None:
            return not self._auto_reconnect_live()
        return not getattr(self, "_slow_reconnect_armed", False)


def tell_back(done: Any, info: Any) -> None:
    try:
        done(info)
    except Exception:
        log.debug("account use: the answer not taken", exc_info=True)
