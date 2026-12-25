"""A film, an episode or an archive stretch whose connection drops in the
middle (MainWindow mixin): never taken for its end. The player says where it
broke off (``EmbeddedPlayer.dropped``), and the title is opened again there -
soon, then further apart - while "Reconnecting…" stands over the picture. No
next episode, no watched mark. Play opens it again at once; Stop, or anything
else played, ends it; paused, it stays paused. With the reconnect off it is only said, and Play goes
on from there."""
from __future__ import annotations

import time
from dataclasses import dataclass

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core.log import log
from ..i18n import tr
from .mw_account_use import tell

KINDS = ("movie", "vod", "episode")
#: Seconds before each try; the last is kept to.
WAITS = (1.0, 3.0, 5.0, 10.0, 15.0, 30.0)
#: No picture for this long from the first drop: given up, said.
GIVE_UP_S = 900.0
#: A try that says nothing at all (the home server's refusal) counts as
#: failed after this long.
SILENT_MS = 20_000
#: What a try must play for the next drop to be a new one.
PROGRESS_S = 10.0


def _short(end: float, at: float, whole: float) -> bool:
    """Whether *at* is too far from *end* for a title of *whole* seconds to
    have reached it: headers say a little more than there is."""
    return end - at > max(30.0, 0.05 * whole)


@dataclass
class _Drop:
    key: object
    kind: str
    at: float
    since: float
    lp: dict | None = None          # the play it waits on; any other ends it
    tries: int = 0
    waiting: bool = False


class _TitleDropMixin:
    _title_drop: _Drop | None = None

    def _title_dropped(self, at: float) -> None:
        """(the player) A title's stream ended at *at*, far from its end."""
        lp = getattr(self, "_last_playback", None) or {}
        if lp.get("kind") not in KINDS or lp.get("key") is None:
            self._on_player_finished()      # nothing known of it: as before
            return
        self._save_resume_position()
        tell(self, "dropped")       # the account in use elsewhere?
        drop = self._title_drop
        if (drop is None or drop.key != lp["key"] or drop.kind != lp["kind"]
                or abs(at - drop.at) > PROGRESS_S):
            drop = self._title_drop = _Drop(lp["key"], lp["kind"], at, time.monotonic())
        self._title_wait(drop)

    def _title_failed(self) -> bool:
        """(_playback_error) Whether it was a try to go on with a title that
        dropped: the next one follows, nothing diagnosed."""
        drop, lp = self._title_drop, getattr(self, "_last_playback", None) or {}
        if (drop is None or lp.get("key") != drop.key or lp.get("kind") != drop.kind
                or getattr(self, "_reconnect_off", False)):
            return False
        paused = getattr(self.player, "_user_paused", False)
        if self.player is not None:
            self.player.current_url = None
        if paused:
            # Opened again it would play: it waits for Play instead.
            drop.lp, drop.waiting = self._last_playback, True
            log.info("title: paused - not opened again by itself")
            self._show_stream_error(tr("status_stream_dropped"))
            return True
        self._title_wait(drop)
        return True

    def _title_wait(self, drop: _Drop) -> None:
        drop.lp, drop.waiting = self._last_playback, True
        if (not self._auto_reconnect_live()
                or time.monotonic() - drop.since > GIVE_UP_S):
            log.info("title: not opened again by itself")
            self._show_stream_error(tr("status_stream_dropped"))
            return
        wait = WAITS[min(drop.tries, len(WAITS) - 1)]
        drop.tries += 1
        log.info("title: broke off at %.0f s - try %d in %.0f s", drop.at, drop.tries, wait)
        self._set_status(tr("status_reconnecting"), emphasis=True)
        self.player.set_overlay_info(tr("status_reconnecting"))
        n = drop.tries
        QTimer.singleShot(int(wait * 1000), lambda: self._title_due(drop, n))

    def _title_waits(self) -> _Drop | None:
        """The drop the player stands at, or None: Stop, a seek back into
        what is held, or another play ended it."""
        drop = self._title_drop
        if (drop is None or not drop.waiting or sip.isdeleted(self) or self.player is None
                or getattr(self, "_reconnect_off", False)
                or drop.lp is not getattr(self, "_last_playback", None)):
            return None
        if self.player.current_url is not None and not self.player.at_drop():
            return None
        return drop

    def _title_due(self, drop: _Drop, n: int) -> None:
        if self._title_waits() is not drop or drop.tries != n:
            return
        if self._offline():
            QTimer.singleShot(5000, lambda: self._title_due(drop, n))
            return
        self._title_reopen(drop)

    def _title_resume(self) -> bool:
        """(Play pressed) Whether a title that dropped was opened again."""
        drop = self._title_waits()
        if drop is None:
            return False
        drop.since, drop.tries = time.monotonic(), 1
        self._title_reopen(drop)
        return True

    def _title_reopen(self, drop: _Drop) -> None:
        lp = drop.lp or {}
        drop.waiting = False
        n = drop.tries
        self._reconnect_key = drop.key
        self._sp_start_once = (drop.key, max(0.0, drop.at - 2.0))
        ctx, self._replay_resume = self.series_ctx, getattr(self, "_playing_resume", None)
        if drop.kind == "episode":
            self.series_ctx = lp.get("series_ctx") or ctx
            self._ep_queue_override = lp.get("ep_queue") or []
            self._ep_index_override = lp.get("ep_index", -1)
        try:
            self._start_playback(lp["url"], lp["title"], lp["icon_url"], drop.key, drop.kind,
                                 record=False, item=lp.get("item"), to_cast=False,
                                 own_buffer=lp.get("own_buffer", True))
        finally:
            self.series_ctx, self._replay_resume = ctx, None

        def quiet(paused: bool = False) -> None:
            # Neither a picture nor an error came of it.
            if (sip.isdeleted(self) or self._title_drop is not drop or drop.waiting
                    or drop.tries != n or getattr(self, "_reconnect_off", False)):
                return
            now = getattr(self, "_last_playback", None) or {}
            if now.get("key") != drop.key or now.get("kind") != drop.kind:
                return
            p = self.player
            if p.current_url is not None and not p.at_drop():
                if getattr(p, "_frame_told", True):
                    return
                # Paused, nothing is told of a picture: no sign it failed. A
                # whole wait again once it plays.
                held = getattr(p, "_user_paused", False)
                if held or paused:
                    QTimer.singleShot(SILENT_MS, lambda: quiet(held))
                    return
            self._title_wait(drop)
        QTimer.singleShot(SILENT_MS, quiet)
