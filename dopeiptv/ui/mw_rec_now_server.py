"""Record now through the paired home server (`_RecNowServerMixin`;
core/server_link.add_job asks, services/server_rec.py answers there).

A live channel of a source the server records for this computer
(mw_home_server's ``_hs_takes``: paired to record, Settings > Home server's
Record on the server on, a source it serves) is recorded with Record now
where the person chose in the record menu - ``WHERE_KEY``, this computer's
choice: on the server (``SERVER``, the default), on this computer
(``HERE``, as before) or on both (``BOTH``). The server records it as a
job of its own from now - "until stopped" as long as it holds one
(``UNTIL_STOPPED_S``, its day) - kept in its library (Recordings, the
server's). The channel this computer watches through the server is
recorded there from the connection it already has (services/
server_recorder's ride); any other takes a connection of the server's -
asked first where the account's limit is one or not known
(``_hs_connection_ok``). Both: this computer records too, its own way (the
player's stream while it plays the channel - through the server, so no
connection more). A server that does not answer or refuses says why, and
for the server alone recording here is offered on a card - never a
question left on this screen while TV mode or the phone asked.

What plays privately is never sent to the server: it records here alone,
as before (``privacy.playback_private``). The recordings this window
started there (``_rnow_jobs``) are shown as recording wherever this
computer's are - the record menu with Stop, the REC mark, TV mode's Record,
the phone's Now playing (``_rnow_live``) - and stopped from there
(``_rnow_stop``); the server is asked about them every ``LOOK_S`` while
any runs, and one it no longer records is let go of quietly.
"""
from __future__ import annotations

import time
from typing import Any

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QAction, QActionGroup

from ..core import privacy
from ..core.log import log
from ..core.privacy import for_log
from ..core.workers import run_async
from ..i18n import tr
from .widgets import submenu

#: Where Record now records - this computer's own choice.
WHERE_KEY = "home_server_rec_now"
SERVER, HERE, BOTH = "server", "here", "both"
WHERES = (SERVER, HERE, BOTH)
#: "Until stopped" on the server: as long as it holds a job (its LENGTH_MAX).
UNTIL_STOPPED_S = 24 * 3600
#: The server asked about the recordings started here this often (seconds).
LOOK_S = 30
#: A synthetic job's id: the server's job id after it.
PREFIX = "srv:"


def _sl() -> Any:
    from ..core import server_link
    return server_link


def where_words(where: str) -> str:
    """The record menu's words for *where*."""
    return {SERVER: tr("rec_where_server"), HERE: tr("set_card_this_computer"),
            BOTH: tr("rec_where_both")}.get(where, tr("rec_where_server"))


class _RecNowServerMixin:
    """MainWindow mixin: Record now on the paired home server."""

    _rnow_jobs: dict[str, dict] = {}
    _rnow_timer: QTimer | None = None

    def _rnow_where(self) -> str:
        """Where Record now records, as chosen (the server by default)."""
        where = str(self.settings.value(WHERE_KEY, SERVER) or SERVER)
        return where if where in WHERES else SERVER

    def _rnow_source(self, source: str | None) -> str:
        """A caller with no explicit target is recording from the current list."""
        return str(self._rec_source().get("source") or "") if source is None else source

    def _rnow_offered(self, it: Any, source: str | None = None) -> bool:
        """Whether Record now of live channel row *it* may go to the server."""
        if not isinstance(it, dict) or it.get("stream_id") is None:
            return False
        takes = getattr(self, "_hs_takes", None)
        return bool(callable(takes) and takes(self._rnow_source(source)))

    def _rnow_menu(self, menu: Any, it: Any, source: str | None = None) -> None:
        """The record menu's choice of where Record now records - only where
        the server may record it."""
        if not self._rnow_offered(it, source):
            return
        now = self._rnow_where()
        sub = submenu(menu, tr("rec_where", where=where_words(now)))
        group = QActionGroup(sub)
        group.setExclusive(True)
        for where in WHERES:
            act = QAction(where_words(where), sub)
            act.setCheckable(True)
            act.setChecked(where == now)
            act.triggered.connect(lambda _c=False, w=where: self._rnow_pick(w))
            group.addAction(act)
            sub.addAction(act)

    def _rnow_pick(self, where: str) -> None:
        if where in WHERES:
            self.settings.setValue(WHERE_KEY, where)
            log.info("recordings: Record now records on %s", where)

    def _rnow_playing(self, key: Any, source: str) -> bool:
        player = getattr(self, "_rec_player_source", self._rec_source)
        return bool(source and getattr(self, "_playing_group", "live") == "live"
                    and str(getattr(self, "_playing_key", None)) == str(key)
                    and player().get("source") == source)

    def _rnow_rides(self, key: Any, source: str | None = None) -> bool:
        """The player reads channel *key* through the server now: the
        server records it from that very connection."""
        owns = getattr(self, "_hsw_owns_player", None)
        return bool(self._rnow_playing(key, self._rnow_source(source))
                    and callable(owns) and owns())

    def _rnow_take(self, it: dict, minutes: int | None, title_override: str | None,
                   source: str | None = None) -> bool:
        """Record now of *it* as chosen: sent to the server (and, for both,
        False so this computer records too). True: nothing more here - sent,
        or the person cancelled."""
        source = self._rnow_source(source)
        if not self._rnow_offered(it, source):
            return False
        where = self._rnow_where()
        if where == HERE:
            return False
        key = self._item_key(it)
        if privacy.playback_private("live", key):
            return False                # recorded here alone, as before
        if not self._rnow_rides(key, source):
            way = self._hs_connection_ok(source, "hs_rec_here_btn")
            if way == "here":
                return False
            if way != "server":
                return True             # cancelled: nothing anywhere
        self._rnow_send(it, minutes, title_override, where == BOTH, source)
        return where != BOTH

    def _rnow_send(self, it: dict, minutes: int | None, title_override: str | None,
                   both: bool, source: str | None = None) -> None:
        sl = _sl()
        paired = self._hs_paired()
        if paired is None:
            return
        from .notices import hub_of
        # Keep the local id for the player's REC mark and the refusal
        # card, even when the server knows this source under another id.
        local = self._rnow_source(source)
        rec_id = getattr(self, "_hs_rec_id", None)
        remote = rec_id(local) if callable(rec_id) else local
        stream, key = str(it["stream_id"]), str(self._item_key(it))
        title = title_override or self.channel_display_name(it)
        name = str(it.get("name") or "")
        start = int(time.time())
        stop = start + (int(minutes) * 60 if minutes else UNTIL_STOPPED_S)
        length = tr("rec_until_stopped") if minutes is None else tr("rec_for_minutes", n=minutes)

        def ok(job: Any) -> None:
            jid = str(getattr(job, "id", "") or "")
            if jid:
                self._rnow_jobs = dict(self._rnow_jobs)
                self._rnow_jobs[jid] = {"title": title, "start": float(start),
                                        "stop": float(getattr(job, "stop", 0) or stop),
                                        "key": key, "source": local}
                self._rnow_watch()
            log.info("recordings: recording now on the server - %s", for_log(title))
            hub_of(self).post("● " + tr("hs_rec_now_started", title=title, length=length),
                              ms=6000)
            self._recordings_changed()
            look = getattr(self, "_rec_srv_look", None)
            if callable(look):
                look(force=True)

        def here() -> None:
            if local == self._rnow_source(None) or self._rnow_playing(key, local):
                self._record_now(it, minutes, title_override, where=HERE, source=local)

        def done(got: tuple[str, Any]) -> None:
            if got[0] == "ok":
                ok(got[1])
                return
            from .mw_home_server import error_words
            log.info("recordings: the server did not take Record now (%s)", got[1])
            why = error_words(got[1])
            # Said where it is seen later too - TV mode, the phone - never a
            # question left on this screen: a card, with recording here for
            # the server alone (both: this computer records already).
            if both:
                hub_of(self).post(tr("hs_rec_now_failed", why=why), level="warning")
            else:
                hub_of(self).post(tr("hs_rec_now_failed", why=why), level="warning",
                                  action=here, action_label=tr("hs_rec_here_btn"), decide=True)
        from .mw_home_server import _try
        run_async(self.pool, _try(lambda: sl.add_job(paired, remote, stream, title, start, stop,
                                                     channel=name)),
                  done, lambda _m: done(("err", sl.BAD_ANSWER)))

    def _rnow_live(self) -> list[dict]:
        """The recordings this window started on the server that still run,
        as the recorder's jobs look (``PREFIX`` before the server's id; the
        one of what plays ``inplayer``)."""
        now = time.time()
        out = []
        for jid, j in list(self._rnow_jobs.items()):
            if j["stop"] <= now:
                continue
            out.append({"id": PREFIX + jid, "title": j["title"], "start": j["start"],
                        "stop": j["stop"], "status": "recording", "server": True,
                        "inplayer": self._rnow_playing(j["key"], j["source"])})
        return out

    def _rnow_stop(self, jid: str) -> bool:
        """A recording started here on the server stopped there (*jid* as
        ``_rnow_live`` names it). False when it is none of them."""
        if not jid.startswith(PREFIX):
            return False
        jid = jid[len(PREFIX):]
        j = self._rnow_jobs.get(jid)
        paired = self._hs_paired()
        if j is None or paired is None:
            return False
        sl = _sl()
        self._rnow_jobs = {k: v for k, v in self._rnow_jobs.items() if k != jid}
        log.info("recordings: stopped on the server - %s", for_log(str(j.get("title") or "")))
        send = getattr(self, "_rec_srv_send", None)
        if callable(send):
            send(lambda: sl.cancel_job(paired, jid), "hs_job_cancelled")
        else:
            from .mw_home_server import _try
            run_async(self.pool, _try(lambda: sl.cancel_job(paired, jid)),
                      lambda _g: None, lambda _m: None)
        self._recordings_changed()
        return True

    def _rnow_watch(self) -> None:
        if self._rnow_timer is None:
            timer = self._rnow_timer = QTimer(self)
            timer.setInterval(LOOK_S * 1000)
            timer.timeout.connect(self._rnow_look)
        if not self._rnow_timer.isActive():
            self._rnow_timer.start()

    def _rnow_look(self) -> None:
        """The server asked which of the recordings started here it still
        records; those it does not are let go of."""
        if not self._rnow_live():
            if self._rnow_jobs:
                self._rnow_jobs = {}
                self._recordings_changed()
            if self._rnow_timer is not None:
                self._rnow_timer.stop()
            return
        paired = self._hs_paired()
        if paired is None:
            return
        sl = _sl()
        from .mw_home_server import _try

        def done(got: tuple[str, Any]) -> None:
            if got[0] != "ok":
                return                  # not answered: kept, asked again
            running = {str(j.id) for j in got[1] if j.state in ("scheduled", "held", "recording")}
            gone = [jid for jid in self._rnow_jobs if jid not in running]
            if gone:
                self._rnow_jobs = {k: v for k, v in self._rnow_jobs.items() if k not in gone}
                self._recordings_changed()
        run_async(self.pool, _try(lambda: sl.jobs(paired)), done, lambda _m: None)
