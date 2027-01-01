"""The paired home server's recordings in the Recordings place
(``RecServer``, a base of ui/mw_place_rec.py's mixin; core/server_link.py
asks the server, services/server_rec.py answers there).

Two libraries that never mix, as Music has them (ui/mw_music_server.py):
this computer's recordings (``OWN``) and the server's (``SERVER``) - the
place shows one at a time, picked under LIBRARY in the left column, each
with how many recordings it holds (``LIB_KEY`` the one shown last). LIBRARY
is there only while this computer is paired with a server that answered:
never for a child's device or in a kids profile (a kids profile plays no
recording: mw_profiles' KIDS_NEVER), and nothing is said of a server that
never answered.

The server's library has the categories this computer's has - All
recordings, Active & scheduled, Upcoming - then the server's own folders
(``FOLDER``); its header carries the server's pill and "plays through the
home server". Over All recordings, "Recording now and next" shows what the
server records and is to record (``GET /api/v1/jobs``: what this device
may see there); a device paired to record stops one that records, cancels
one to come or gives it new times, and takes one done off the list
(``DELETE`` / ``PATCH``) - one paired to watch alone only sees them. A
recording of the server's plays from it through the app's relay
(mw_home_server's ``_hs_rec_play``), and is deleted there by a device that
may run the server (``admin``), asked first.

The server is asked - its recordings and its jobs, on the pool - as the
place shows (at most every ``LOOK_S``), every ``LOOK_S`` while its library
shows, and again after a change made here; what it said last stays shown
when it does not answer, with why. Everything it says is plain text; the
window's thread never waits for the network.
"""
from __future__ import annotations

import time
from typing import Any

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QListWidgetItem, QMenu

from ..core.log import log
from ..core.privacy import for_log
from ..core.workers import run_async
from ..i18n import tr
from .theme import P

#: The two libraries.
OWN, SERVER = "own", "server"
#: The library shown last (this computer's choice).
LIB_KEY = "rec_library"
#: A folder of the server's in the left column: (FOLDER, its name).
FOLDER = "srvfolder"
#: The categories every library has (ui/mw_place_rec's JOBS, UPCOMING).
JOBS, UPCOMING = "__jobs__", "__upcoming__"
#: The server asked again at most this often (seconds), and this often
#: while its library shows.
LOOK_S = 30.0


def _sl() -> Any:
    from ..core import server_link
    return server_link


class RecServer:
    """The server's recordings beside this computer's (the module's docstring)."""

    _rec_at = OWN
    #: (server id, its recordings, its jobs) as it said them last.
    _rec_srv: tuple | None = None
    _rec_srv_error = ""
    _rec_srv_asking = False
    _rec_srv_again = False
    _rec_srv_asked = 0.0
    _rec_srv_picked = False
    _rec_srv_timer: QTimer | None = None
    #: This computer's recordings, counted as All recordings last listed them.
    _rec_own_n: int | None = None

    # -- may it be had ----------------------------------------------------------------------
    def _rec_srv_paired(self) -> Any:
        """The paired server whose recordings this computer may have; None
        for a child's device, a kids profile, a device that may not watch."""
        paired = self._hs_paired() if hasattr(self, "_hs_paired") else None
        if paired is None or paired.kids or not paired.may("watch"):
            return None
        kids = getattr(self, "_profile_kids", None)
        if callable(kids) and kids():
            return None
        return paired

    def _rec_srv_offered(self) -> bool:
        """Whether LIBRARY is in the left column: paired, and the server
        answered."""
        paired = self._rec_srv_paired()
        got = self._rec_srv
        return paired is not None and got is not None and got[0] == paired.sid

    def _rec_server_shown(self) -> bool:
        return self._rec_at == SERVER and self._rec_srv_offered()

    def _rec_srv_may(self, scope: str) -> bool:
        paired = self._rec_srv_paired()
        return paired is not None and paired.may(scope)

    def _rec_srv_gone(self) -> None:
        """No server's recordings to have (any more): what it said let go,
        this computer's own shown."""
        had = self._rec_srv is not None or self._rec_at == SERVER
        self._rec_srv = None
        self._rec_srv_error = ""
        self._rec_srv_asked = 0.0
        if self._rec_srv_timer is not None:
            self._rec_srv_timer.stop()
        if self._rec_at == SERVER:
            self._rec_at = OWN
            self._last_cat.pop("rec", None)
        if had and getattr(self, "mode", "") == "rec":
            self._load_categories()
        else:
            self._rec_side_libs_refresh()

    def _rec_srv_paired_changed(self) -> None:
        """(mw_home_server's _hs_set) Paired anew or forgotten: what was
        said of the server before let go, and asked again where it shows."""
        self._rec_srv_gone()
        if getattr(self, "mode", "") == "rec":
            self._rec_srv_look(force=True)

    # -- asking the server ------------------------------------------------------------------
    def _rec_srv_look(self, force: bool = False) -> None:
        """The server's recordings and jobs, asked on the pool (the place's
        show, every LOOK_S while its library shows, after a change here)."""
        paired = self._rec_srv_paired()
        if paired is None:
            if self._rec_srv is not None or self._rec_at == SERVER:
                self._rec_srv_gone()
            else:
                self._rec_side_libs_refresh()
            return
        if self._rec_srv is not None and self._rec_srv[0] != paired.sid:
            self._rec_srv_gone()            # another server now
        if self._rec_srv_asking:
            self._rec_srv_again = self._rec_srv_again or force
            return
        now = time.monotonic()
        if not force and self._rec_srv_asked and now - self._rec_srv_asked < LOOK_S:
            return
        self._rec_srv_asking = True
        sl = _sl()

        def work() -> tuple[str, Any]:
            try:
                recs = sl.recordings(paired)
            except sl.LinkError as e:
                return "error", e.code
            try:
                jobs: list | None = sl.jobs(paired)
            except sl.LinkError as e:
                log.info("recordings: the server's jobs were not read (%s)", e.code)
                jobs = None
            return "ok", (recs, jobs)

        def done(got: tuple[str, Any]) -> None:
            self._rec_srv_asking = False
            self._rec_srv_asked = time.monotonic()
            again, self._rec_srv_again = self._rec_srv_again, False
            now_paired = self._rec_srv_paired()
            if now_paired is not None and now_paired.sid == paired.sid:
                kind, value = got
                if kind == "error" and value == sl.SCOPE:
                    # It may not see the recordings (any more): asked again
                    # as the place is shown next, for when it may.
                    self._rec_srv_gone()
                    self._rec_srv_asked = time.monotonic()
                elif kind == "error":
                    # Not reached: what was read before stays as it is;
                    # where its library shows, why is said there.
                    self._rec_srv_error = str(value)
                    if self._rec_server_shown() and getattr(self, "mode", "") == "rec":
                        self._rp_head()
                else:
                    self._rec_srv_took(paired, *value)
            if again:
                self._rec_srv_look(force=True)

        run_async(self.pool, work, done, lambda _m: done(("error", sl.UNREACHABLE)))

    def _rec_srv_took(self, paired: Any, recs: list, jobs: list | None) -> None:
        """What the server said, kept - and shown where it changed what the
        place shows."""
        old = self._rec_srv
        if jobs is None:
            jobs = list(old[2]) if old is not None else []
        self._rec_srv = (paired.sid, list(recs), list(jobs))
        self._rec_srv_error = ""
        if old is None and self._rec_srv_wanted():
            self._rec_library_pick(SERVER, picked=False)
            return
        self._rec_side_libs_refresh()
        if getattr(self, "mode", "") != "rec":
            return
        if old is None:
            self._rp_head()                 # two libraries now: the line says which
            return
        if self._rec_at != SERVER or (old[1], old[2]) == (self._rec_srv[1], self._rec_srv[2]):
            return
        if self._rec_srv_folders(old[1]) != self._rec_srv_folders(self._rec_srv[1]):
            self._load_categories()
        else:
            self._load_items(self._rp_cat())

    def _rec_srv_wanted(self) -> bool:
        """The server's library was the one shown last, and none was picked
        since the window came up: it is shown again."""
        return (str(self.settings.value(LIB_KEY, OWN) or OWN) == SERVER
                and not self._rec_srv_picked)

    def _rec_srv_watch(self) -> None:
        """Asked every LOOK_S while the server's library shows."""
        on = self._rec_server_shown() and self._place_rec_showing()
        timer = self._rec_srv_timer
        if on and timer is None:
            timer = self._rec_srv_timer = QTimer(self)
            timer.setInterval(int(LOOK_S * 1000))
            timer.timeout.connect(self._rec_srv_tick)
        if timer is not None:
            if on and not timer.isActive():
                timer.start()
            elif not on and timer.isActive():
                timer.stop()

    def _rec_srv_tick(self) -> None:
        if self._rec_server_shown() and self._place_rec_showing():
            self._rec_srv_look(force=True)
        else:
            self._rec_srv_watch()

    # -- picking a library ------------------------------------------------------------------
    def _rec_library_pick(self, which: str, picked: bool = True) -> None:
        """This computer's recordings or the server's shown - each from All
        recordings, its own filter."""
        if which == SERVER and not self._rec_srv_offered():
            which = OWN
        if picked:
            self._rec_srv_picked = True
        if which == self._rec_at:
            self._rec_side_libs_refresh()
            return
        self._rec_at = which
        self.settings.setValue(LIB_KEY, which)
        self._last_cat.pop("rec", None)
        search = getattr(self, "search", None)
        if search is not None and search.text():
            search.blockSignals(True)
            search.clear()
            search.blockSignals(False)
        if getattr(self, "mode", "") == "rec":
            self._load_categories()
            page = getattr(self, "_rp_page", None)
            if page is not None:
                page.scroll_to_top()
        if which == SERVER:
            self._rec_srv_look()
        self._rec_srv_watch()

    def _rec_side_lib_pick(self, item: Any) -> None:
        if item is not None and getattr(self, "mode", "") == "rec":
            self._rec_library_pick(str(item.data(Qt.ItemDataRole.UserRole) or OWN))

    def _rec_own_count(self) -> int:
        if self._rec_own_n is None:
            self._rec_own_n = len(self._rec_disk()[0])
        return self._rec_own_n

    def _rec_side_libs_refresh(self) -> None:
        """LIBRARY in the left column: in Recordings while the server's
        recordings are to be had, each library with its count, the one
        shown picked - as Music's (mw_music_server)."""
        side = getattr(self, "_rec_side_libs", None)
        if side is None:
            return
        offered = getattr(self, "mode", "") == "rec" and self._rec_srv_offered()
        self._rec_side_lib_title.setVisible(offered)
        side.setVisible(offered)
        if not offered:
            return
        from .mw_music_server import COUNT_ROLE, _icon_of
        paired, got = self._rec_srv_paired(), self._rec_srv
        rows = [(OWN, tr("set_card_this_computer"), self._rec_own_count()),
                (SERVER, f"{tr('hs_title')} · {paired.name}", len(got[1]))]
        title = tr("local_place_library")
        signature = (tuple(rows), title, P["text2"], P["accent"])
        if self.__dict__.get("_rec_side_libs_sig") != signature:
            self._rec_side_libs_sig = signature
            self._rec_side_lib_title.setText(title.upper())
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
                            name + ", " + tr("rec_n_recordings_one" if n == 1
                                             else "rec_n_recordings", n=n))
            side.setFixedHeight(sum(side.sizeHintForRow(i) for i in range(side.count()))
                                + 2 * side.frameWidth() + 2)
        current = 1 if self._rec_at == SERVER else 0
        if side.currentRow() != current:
            side.blockSignals(True)
            side.setCurrentRow(current)
            side.blockSignals(False)

    # -- the left column and the list -------------------------------------------------------
    @staticmethod
    def _rec_srv_folders(recs: list) -> list[str]:
        return sorted({r.folder for r in recs if r.folder}, key=str.casefold)

    def _rec_categories(self) -> list[tuple[str, Any]]:
        """Recordings' categories for the library shown: All recordings,
        Active & scheduled, Upcoming, then its folders."""
        rows: list[tuple[str, Any]] = [(tr("rec_all_recordings"), None),
                                       (tr("rec_active_scheduled"), JOBS),
                                       (tr("rec_upcoming"), UPCOMING)]
        if self._rec_server_shown():
            rows += [(name, (FOLDER, name)) for name in self._rec_srv_folders(self._rec_srv[1])]
        else:
            rows += [(rel, rel) for rel in self._rec_disk()[1]]
        return rows

    def _rec_srv_rows(self, recs: list) -> list[dict]:
        """The server's recordings as the list's rows."""
        sid = self._rec_srv[0] if self._rec_srv is not None else ""
        return [{"name": r.title, "_key": f"srv:{sid}:{r.id}", "_srv": r.id,
                 "_srv_fmt": r.format, "_channel": r.channel, "_start": r.start,
                 "_length": r.length or 0, "_size": r.size, "added": str(r.start),
                 "stream_icon": "", "_desc": "", "_kind": "srvrec", "_filename": r.title,
                 "_hidden": r.hidden}
                for r in recs]

    def _rec_srv_load_items(self, cat: Any) -> None:
        """The list of the server's library: its recordings in the order
        picked, as this computer's are, or its jobs."""
        got = self._rec_srv
        if got is None:
            self.all_items = []
            self._apply_filter()
            return
        if cat in (JOBS, UPCOMING):
            jobs = self._rec_srv_jobs_in_order(got[2])
            if cat == UPCOMING:
                jobs = [j for j in jobs if j.state in ("scheduled", "held")]
            self.all_items = [self._rec_srv_job_item(j) for j in jobs]
            self._apply_filter()
            return
        recs = got[1]
        if isinstance(cat, tuple) and len(cat) == 2 and cat[0] == FOLDER:
            recs = [r for r in recs if r.folder == cat[1]]
        rows = self._rec_srv_rows(recs)
        lengths = {r["_key"]: float(r["_length"] or 0) for r in rows}
        self._load_recordings_grouped(
            rows, path_of=lambda f: str(f.get("_key") or ""),
            length=lambda k: lengths.get(k, 0.0) or self._rp_resume(k)[1])

    @staticmethod
    def _rec_srv_jobs_in_order(jobs: list) -> list:
        """What records first, then what is to come soonest first, then the
        rest newest first."""
        def order(j: Any) -> tuple[int, int]:
            if j.state == "recording":
                return (0, j.start)
            if j.state in ("scheduled", "held"):
                return (1, j.start)
            return (2, -j.start)
        return sorted(jobs, key=order)

    def _rec_srv_job_item(self, j: Any) -> dict:
        """A job of the server's as the list's row - its state as the
        place's job cards read it (``_srvjob``)."""
        sid = self._rec_srv[0] if self._rec_srv is not None else ""
        status = "scheduled" if j.state == "held" else j.state
        title = tr("hs_status_private") if j.private else (j.title or j.channel)
        job = {"id": j.id, "title": title, "channel": j.channel, "start": j.start,
               "stop": j.stop, "status": status, "_held": j.state == "held",
               "error": j.error, "stream_icon": ""}
        return {"name": title, "_key": f"srvjob:{sid}:{j.id}", "_kind": "recjob",
                "_status": status, "_srvjob": job, "_held": False, "_elsewhere": False,
                "_error": j.error, "_path": "", "stream_icon": ""}

    def _rec_srv_pending(self) -> list[dict]:
        """What the server records now and is to record, as rows - for
        "Recording now and next" over its All recordings."""
        from ..core import rec_view
        got = self._rec_srv
        if got is None:
            return []
        items = [self._rec_srv_job_item(j) for j in got[2]]
        by_id = {it["_srvjob"]["id"]: it for it in items}
        return [by_id[j["id"]] for j in rec_view.pending(it["_srvjob"] for it in items)]

    def _rec_srv_recording(self) -> bool:
        got = self._rec_srv
        return got is not None and any(j.state == "recording" for j in got[2])

    def _rec_srv_note(self, place: Any) -> bool:
        """The calm word of the server's library where it shows nothing;
        False for this computer's (its own words)."""
        if not self._rec_server_shown():
            return False
        from .mw_home_server import error_words
        if place.view.model_.rowCount():
            place.set_note("")
        elif self.search.text().strip():
            place.set_note(tr("tmdb_no_results"))
        elif self._rec_srv_error:
            place.set_note(error_words(self._rec_srv_error))
        elif self._rp_jobs_view():
            place.set_note(tr("rec_no_upcoming"))
        else:
            place.set_note(tr("hs_rec_none"))
        return True

    def _rec_srv_header(self, place: Any, count: str) -> str:
        """The header for the library shown: the server's pill and, with
        the count, that it plays through the server; this computer's named
        as such while there are two to choose from, else as it was."""
        from .list_place import line_of
        offered = self._rec_srv_offered()
        place.set_libraries(offered)
        paired = self._rec_srv_paired() if self._rec_server_shown() else None
        if paired is None:
            place.set_origin("", None)
            if offered:
                return line_of([tr("set_card_this_computer"), count])
            return count
        place.set_origin(paired.name, self._hs_pill_icon,
                         tr("hs_stream_from", name=f"{tr('hs_title')} · {paired.name}"))
        return line_of([count, tr("music_srv_via")])

    # -- what is done with them -------------------------------------------------------------
    def _rec_srv_job_menu(self, it: dict, at: Any) -> None:
        """A job of the server's: stopped, cancelled, given new times or
        taken off its list - by a device paired to record; one paired to
        watch alone only sees it."""
        job = it.get("_srvjob") or {}
        if not self._rec_srv_may("record") or not job.get("id"):
            return
        m = QMenu(self)
        status = job.get("status")
        if status == "recording":
            m.addAction(tr("rec_stop_recording"), lambda: self._rec_srv_cancel(it))
        elif status == "scheduled":
            m.addAction(tr("rec_edit_times"), lambda: self._rec_srv_times(it))
            m.addAction(tr("rec_cancel_scheduled"), lambda: self._rec_srv_cancel(it))
        else:
            m.addAction(tr("rec_remove_from_list"), lambda: self._rec_srv_cancel(it))
        m.exec(at)

    def _rec_srv_send(self, job: Any, said: str) -> None:
        """*job* to the server on the pool; *said* in passing once it took
        it, why not where it did not - and the server asked again."""
        from .mw_home_server import _try, error_words
        from .notices import hub_of
        from . import message_box

        def done(got: tuple[str, Any]) -> None:
            if got[0] != "ok":
                message_box.warning(self, tr("hs_title"), error_words(got[1]))
            else:
                hub_of(self).note(tr(said))
            self._rec_srv_look(force=True)
        run_async(self.pool, _try(job), done, lambda _m: None)

    def _rec_srv_cancel(self, it: dict) -> None:
        """Cancelled on the server - one that records stopped there, one
        done taken off its list."""
        paired = self._rec_srv_paired()
        job = it.get("_srvjob") or {}
        jid = str(job.get("id") or "")
        if paired is None or not jid or not paired.may("record"):
            return
        sl = _sl()
        log.info("recordings: cancelled on the server - %s", for_log(str(job.get("title") or "")))
        self._rec_srv_send(lambda: sl.cancel_job(paired, jid), "hs_job_cancelled")

    def _rec_srv_times(self, it: dict) -> None:
        """A recording still to come on the server given new times."""
        paired = self._rec_srv_paired()
        job = it.get("_srvjob") or {}
        jid = str(job.get("id") or "")
        if paired is None or not jid or not paired.may("record") \
                or job.get("status") != "scheduled":
            return
        got = self._ask_job_times(str(job.get("title") or ""), int(job.get("start") or 0),
                                  job.get("stop"))
        if got is None:
            return
        start, stop = got
        sl = _sl()
        self._rec_srv_send(lambda: sl.change_job(paired, jid, start, stop), "hs_job_changed")

    def _rec_srv_forget(self, rid: str) -> None:
        """(mw_home_server's _hs_rec_delete) A recording deleted there: out
        of what the server said, and of the list where it shows."""
        got = self._rec_srv
        if got is None:
            return
        self._rec_srv = (got[0], [r for r in got[1] if r.id != rid], got[2])
        self._rec_side_libs_refresh()
        if self._rec_server_shown() and getattr(self, "mode", "") == "rec":
            self._load_items(self._rp_cat())

    def _rec_srv_reveal(self, key: Any) -> bool:
        """(mw_pane_follow) A recording of the server's plays: its library
        shown in Recordings, All recordings, the row picked once it is in.
        False where the server's recordings are not to be had here."""
        if not str(key).startswith("srv:") or not self._rec_srv_offered():
            return False
        self._pending_jump_key = key
        self._pending_jump_cat = None
        self._pending_jump_expires()
        if self._rec_at != SERVER:
            self._rec_at = SERVER
            self.settings.setValue(LIB_KEY, SERVER)
        self._last_cat.pop("rec", None)
        if getattr(self, "mode", "") != "rec":
            self.switch_mode("rec")
        else:
            self._load_categories()
        self._rec_srv_watch()
        return True
