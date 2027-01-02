"""Extracted from main_window.py (mixin); MainWindow inherits this.

Verbatim move - self.* access and behaviour unchanged.
"""

from __future__ import annotations

import os
import shutil
import time
from functools import partial
from collections.abc import Callable
from typing import Any
from ..i18n import tr
from ..core import connections, rec_priority, rec_target, stream_address
from ..core.connections import Use
from ..core.log import log
from ..core.privacy import for_log
from ..core.recording import (DISK_FULL, NO_KEY, NO_NETWORK, NO_RECORDER, NOT_A_STREAM, PLAYER_SAID,
                              PROTECTED, SCRAMBLED, RecordingManager, format_size, free_path,
                              safe_filename)
from .notices import hub_of
from .theme import P
from . import message_box
from .message_box import confirm
from .qt_i18n import format_when
from .mw_timeshift import _TimeshiftMixin
from .widgets import submenu
from PyQt6.QtCore import QDateTime, Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton, QVBoxLayout
from datetime import datetime


# Why a recording stopped or failed, as the recorder says it (English, and
# also what the log shows) -> what the user reads.
# A recording's line stays as long as it runs; the hub wants a bound.
REC_NOTICE_MS = 7 * 24 * 3600 * 1000

_REC_REASONS = {
    "stopped": "rec_reason_stopped",
    "finished": "rec_reason_finished",
    "size limit reached": "rec_reason_size_limit",
    DISK_FULL: "rec_reason_disk_full",
    "recorder stopped unexpectedly": "rec_reason_recorder_died",
    "playback stopped": "rec_reason_playback_stopped",
    "channel changed": "rec_reason_channel_changed",
    "stream error": "rec_reason_stream_error",
    "multiview": "rec_reason_multiview",
    "continued over a new connection": "rec_reason_continued",
    "app closed": "rec_reason_app_closed",
    "no data captured": "rec_reason_no_data",
    NO_RECORDER: "rec_reason_no_recorder",
    "neither ffmpeg nor mpv found": "rec_reason_no_recorder",       # kept from an older version
    "stop time passed before the app could start it": "rec_reason_too_late",
    RecordingManager.NO_ADDRESS: "rec_reason_no_address",
    rec_target.ARCHIVE_UNAVAILABLE: "rec_archive_failed",
    RecordingManager.NO_ROOM: "rec_reason_no_room",
    SCRAMBLED: "rec_reason_scrambled",
    NOT_A_STREAM: "rec_reason_not_a_stream",
    PROTECTED: "rec_reason_protected",
    NO_KEY: "rec_reason_no_key",
    NO_NETWORK: "rec_reason_no_network",
    RecordingManager.SKIPPED: "rec_reason_kept_watching",
    RecordingManager.YIELDED: "rec_reason_yielded",
    RecordingManager.STREAM_ENDED: "rec_reason_stream_error",
    RecordingManager.BUFFER_ENDED: "rec_reason_stream_error",
    "the buffer ended": "rec_reason_stream_error",
    RecordingManager.RETRYING: "rec_retry",
}


def priority_words(level: int) -> str:
    """A recording's priority (core/rec_priority.py) as the person reads it."""
    from ..core import rec_priority
    return tr({rec_priority.LOW: "rec_priority_low",
               rec_priority.HIGH: "rec_priority_high"}.get(level, "rec_priority_normal"))


def priority_box(level: int):
    """A combo of the three priorities, *level* chosen, named for a screen
    reader (the series rule editor, the scheduled recordings window)."""
    from ..core import rec_priority
    box = QComboBox()
    for lv in (rec_priority.LOW, rec_priority.NORMAL, rec_priority.HIGH):
        box.addItem(priority_words(lv), lv)
    box.setCurrentIndex(max(0, box.findData(rec_priority.of({rec_priority.KEY: level}))))
    box.setAccessibleName(tr("rec_priority"))
    return box

#: How long a scheduled recording on a full account waits for an answer
#: before it stops what plays here and records (#52, _rec_win).
REC_WINS_S = 30.0
#: After what played was stopped, how long the account may take to have
#: room before the recording waits as before (_rec_win).
REC_WAY_S = 10.0
#: How long a recording whose rewind buffer lost its connection waits for the
#: player to open the channel again, before it asks for room of its own.
REC_BUFFER_BACK_S = 60.0
#: How long a recording about to stop what plays waits for the home server's
#: word on the player's channel (another device watching it too) - none by
#: then, the channel is counted as kept.
REC_SHARED_WAIT_S = 4.0


def rec_reason(reason: str) -> str:
    """The recorder's reason in the user's language."""
    key = _REC_REASONS.get(reason or "")
    if key:
        return tr(key)
    if (reason or "").startswith("recorder exited early (code "):
        return tr("rec_reason_exit_code",
                  code=reason[len("recorder exited early (code "):-1])
    if (reason or "").startswith(PLAYER_SAID):
        from ..core.own_convert import FORMAT, why_key
        code = reason[len(PLAYER_SAID):]
        if code == str(FORMAT):
            return tr("own_why_format")
        key = why_key(int(code)) if code.isdecimal() else ""
        return tr(key) if key else tr("rec_reason_stream_error")
    return reason or ""


def rec_where(j: dict) -> str:
    """Who records a job the other recorder has (core/rec_claims.py) - a
    `dopeiptv --server`, or dopeIPTV on another computer that shares the
    settings - in the user's words; "" for this window's own."""
    el = j.get("_elsewhere")
    if not el:
        return ""
    return tr("rec_by_server" if el.get("who") == "server" else "rec_by_other_app")


def _live_address(client, stream_id) -> str:
    """(the recorder's thread) A channel's address from the source playing."""
    return client.live_url(stream_id, "ts") or ""


def _source_address(playlist: dict, stream_id) -> str:
    """(the recorder's thread) A channel's address from another source."""
    from ..providers.client import make_client
    return make_client(playlist).live_url(stream_id, "ts") or ""


def _window_live(win, stream_id) -> str:
    """What a recording asks the source playing for (the window's plan for
    MainWindow._links_later)."""
    return win.client.live_url(stream_id, "ts") or ""


def _playing_channel(win, it: dict, source: str) -> bool:
    """A stream id only identifies a channel within its source."""
    return (win._playing_group == "live" and win._playing_key == win._item_key(it)
            and win._rec_player_source().get("source", "") == source)


def close_unanswered(dialog, until: float | None, stay=None) -> None:
    """*dialog* closed with no answer at *until* (a time.time()), or as
    soon as *stay* returns False - looked at twice a second while it is
    open (a question that waits for nobody: _rec_win_ask)."""
    if until is None and stay is None:
        return
    timer = QTimer(dialog)
    timer.setInterval(500)

    def look() -> None:
        try:
            over = ((until is not None and time.time() >= until)
                    or (stay is not None and not stay()))
        except Exception:
            over = True
        if over:
            timer.stop()
            dialog.reject()
    timer.timeout.connect(look)
    timer.start()


#: A job started with Record now (_record_now), not scheduled: held, it is
#: said on a decision card (_rec_note_held), as the person is there.
BY_HAND = "by_hand"


class _RecAnswer:
    """What a recording guard's answer asks, to be done once the play goes
    ahead (called), and what it changes of the app's connections
    (``_RecordingMixin._uses_after``): the recording the player's buffer
    holds stopped (*inplayer*), recordings over their own connection
    stopped (*stops*), one carried on over a new one (*opens*: its url and
    source)."""

    def __init__(self, do: Callable[[], None], inplayer: bool = False,
                 stops: tuple = (), opens: dict | None = None) -> None:
        self.do, self.inplayer, self.stops, self.opens = do, inplayer, stops, opens

    def __call__(self) -> None:
        self.do()

class _RecordingMixin(_TimeshiftMixin):
    """MainWindow mixin: recording, scheduling and timeshift/catch-up controls."""
    def _job_item(self, j: dict) -> dict:
        label = {"recording": "● REC",
                 "scheduled": tr("rec_status_scheduled"),
                 "done": tr("rec_status_done"),
                 "failed": tr("rec_status_failed"),
                 "cancelled": tr("rec_status_cancelled")}.get(
                     j["status"], j["status"])
        start = format_when(j["start"])
        stop = (tr("rec_until_stopped") if j.get("stop") is None
                else datetime.fromtimestamp(j["stop"]).strftime("%H:%M"))
        name = f"[{label}] {j['title']}  ({start} – {stop})"
        if rec_target.is_archive(j):
            name += "  ·  " + tr("rec_archive")
        # Why it failed, where it failed - a bare [Failed] said nothing.
        if j["status"] in ("failed", "cancelled") and j.get("error"):
            name += f"  —  {rec_reason(j['error'])}"
        # Due, and waiting for room on the account (_rec_may_open) - or,
        # on a full account, about to stop what plays (_rec_win).
        held = bool(j.get("_held")) and not j.get("_elsewhere")
        if j["status"] == "scheduled" and held:
            name += f"  —  {self._rec_wait_words(j)}"
        # The server's (or another computer's): it records it, not this window.
        where = rec_where(j)
        if where:
            name += f"  —  {where}"
        # Saved as MP4 (Settings > Recording): while it is copied, and when
        # the .ts had to be kept.
        if j.get("remux") == "running":
            name += f"  —  {tr('rec_mp4_saving')}"
        elif j.get("remux") == "failed":
            name += f"  —  {tr('rec_mp4_kept_ts')}"
        elif j.get("remux") == "subs":
            # Kept as .ts on purpose: teletext and subtitles stay in it.
            name += f"  —  {tr('rec_mp4_kept_subs')}"
        return {"name": name,
                "_job": j["id"], "_key": f"job:{j['id']}",
                "_kind": "recjob", "_status": j["status"],
                # Record anyway only for what this window holds itself.
                "_held": held and not rec_target.guarded(j),
                "_archive": rec_target.is_archive(j),
                "_elsewhere": bool(j.get("_elsewhere")),
                "_error": j.get("error") or "",
                "_path": j.get("path") or "",
                # The recorded channel's logo, so the row isn't iconless.
                "stream_icon": j.get("stream_icon") or ""}

    def _rec_disk(self, folder: str | None = None) -> tuple[list[dict], list[str]]:
        """The recordings in *folder* (None: all) and the folders there are,
        never waiting for a disk that sleeps or a share that is gone: what
        was known then, shown again once the disk has answered."""
        return self.rec.listing(folder, self._rec_disk_late,
                                known=getattr(self, "_rec_disk_shown", False))

    def _rec_disk_late(self) -> None:
        """The recordings' disk answered at last: the place, while it shows,
        drawn from what it said - without asking it once more."""
        self._rec_own_n = None
        if self.mode != "rec" or self._rec_server_shown():
            return
        self._rec_disk_shown = True
        try:
            cats = self.cat_list
            shown = [cats.item(i).data(Qt.ItemDataRole.UserRole) for i in range(cats.count())]
            if [d for _n, d in self._rec_categories()] != shown:
                self._load_categories()
            else:
                cur = cats.currentItem()
                self._load_items(cur.data(Qt.ItemDataRole.UserRole) if cur else None)
        finally:
            self._rec_disk_shown = False

    def _recordings_changed(self) -> None:
        tv = getattr(self, "_tv_rec_changed", None)
        if callable(tv):
            tv()                        # TV mode's Record and REC mark (mw_tv)
        phone = getattr(self, "_phone_rec_private", None)
        if callable(phone):
            phone()                     # which the phone names not (begun privately)
        self._rec_held_cards_settle()
        live = getattr(self, "_rnow_live", None)
        n = self.rec.active_count() + (len(live()) if callable(live) else 0)
        self.rec_indicator.setText(
            f"● REC ({n})" if n > 1 else "● REC")
        self.rec_indicator.setVisible(n > 0)
        if self.player:
            for b in (self.player.rec_btn, self.player.fs_rec_btn):
                b.setToolTip(tr("rec_tooltip_recording", n=n) if n
                             else tr("tooltip_record"))
                b.setStyleSheet(
                    "color:#FF5C5C; font-weight:700;" if n
                    else "color:#FF5C5C;")
        if self.mode == "rec":
            cur = self.cat_list.currentItem()
            self._load_items(
                cur.data(Qt.ItemDataRole.UserRole) if cur else None)
        self._rec_notices()
        self._remux_jobs()
        from . import rec_showings
        rec_showings.request(self)

    def _rec_notices(self) -> None:
        """Each running recording is work on the activity line for as long
        as it runs: a click on it - or its Stop recording in the panel, with
        several - asks before it stops (`_rec_ask_stop`); nothing stops
        without that answer."""
        hub = hub_of(self)
        running = {str(j["id"]): j for j in getattr(self.rec, "jobs", [])
                   if j.get("status") == "recording"}
        shown = self.__dict__.setdefault("_rec_shown", set())
        for jid in list(shown):
            if jid not in running:
                shown.discard(jid)
                hub.end_key("rec:" + jid)
        for jid, j in running.items():
            if jid in shown:
                continue
            shown.add(jid)
            ask = partial(self._rec_ask_stop, j["id"])
            hub.start(tr("notice_recording", title=j.get("title") or ""),
                      key="rec:" + jid, kind="record", mine=True,
                      timeout_ms=REC_NOTICE_MS, cancel=ask, act=ask,
                      cancel_text=tr("rec_stop_recording"))

    def _rec_ask_stop(self, jid) -> bool:
        """Stop the recording *jid*? Asked every time; what has been
        recorded so far is kept. True once it is stopped."""
        j = next((k for k in getattr(self.rec, "jobs", [])
                  if k.get("id") == jid and k.get("status") == "recording"), None)
        if j is None:
            return True                     # it ended meanwhile
        idx = self._choice_dialog(
            tr("rec_stop_ask_title"),
            tr("rec_stop_ask", title=j.get("title") or ""),
            [(tr("rec_stop_recording"), "danger"),
             (tr("rec_keep_recording"), "primary")])
        if idx != 0:
            return False
        self.rec.cancel(jid)
        return True

    def _remux_jobs(self) -> None:
        """A finished recording saved as MP4 (core/recording.py's remux, on
        a thread of its own) is work the window does: a job from its start
        to its end, keyed by its file."""
        hub = hub_of(self)
        running = {str(j.get("path") or ""): j for j in getattr(self.rec, "jobs", [])
                   if j.get("remux") == "running" and j.get("path")}
        shown = self.__dict__.setdefault("_remux_shown", set())
        for path in list(shown):
            if path not in running:
                shown.discard(path)
                hub.end_key("remux:" + path)
        for path, j in running.items():
            if path not in shown:
                shown.add(path)
                hub.start(tr("notice_saving_mp4", title=j.get("title") or ""),
                          key="remux:" + path, kind="record", timeout_ms=30 * 60_000)

    def _on_recording_stopped(self, title: str, reason: str) -> None:
        why = rec_reason(reason)
        self._flash_status(
            "● " + tr("rec_stopped_named", title=title, reason=why))
        if self._player_fs and self.player:
            self.player.set_overlay_info(
                tr("rec_stopped_named", title=title, reason=why))

    def _choice_dialog(self, title: str, message: str,
                       options: list[tuple[str, str]],
                       dont_ask_setting: str | None = None,
                       until: float | None = None, stay=None, *,
                       session_check: tuple[str, Callable[[], None]] | None = None) -> int | None:
        """A compact, themed confirmation dialog (ui/message_box.py). *options*
        is a list of (label, kind) where kind is "primary"/"normal"/"danger";
        returns the index of the clicked option, or None if dismissed. Enter
        answers the first option as it opens - never one that stops or
        deletes something: then the safer choice (message_box.enter_index;
        TV mode's question opens on it too). When
        *dont_ask_setting* is given, a "Don't show this again" checkbox is
        added; ticking it and choosing an option stores "true" under that key
        (so a caller can suppress the prompt next time; it's resettable in
        Settings).

        While the phone remote does something (mw_phone), the question is
        the phone's: asked there in the same words with the same choices,
        never left waiting on this screen with nobody at it. In TV mode it
        is TV mode's (mw_tv's _tv_ask): large, answered with the remote.

        *until* (a time.time()) closes it with no answer then, and *stay*,
        asked twice a second, sooner once it returns False - a question
        that waits for nobody (_rec_win_ask)."""
        ask = getattr(self, "_phone_ask_hook", None)
        if ask is not None:
            return ask(title, message, options, dont_ask_setting)
        tv_ask = getattr(self, "_tv_ask", None)
        if getattr(self, "_tv_on", False) and callable(tv_ask):
            if session_check:
                return tv_ask(title, message, options, until=until, stay=stay, session_check=session_check)
            if until is None and stay is None:
                return tv_ask(title, message, options, dont_ask_setting)
            return tv_ask(title, message, options, dont_ask_setting, until=until, stay=stay)
        kind = (message_box.WARNING if any(k == message_box.DANGER for _l, k in options)
                else message_box.QUESTION)
        d = message_box.MessageDialog(self, title, message, kind=kind, options=options,
                                      default=message_box.enter_index(options), escape=None)
        dont = d.add_check(session_check[0]) if session_check else (
            d.add_check(tr("dont_show_again")) if dont_ask_setting else None)
        close_unanswered(d, until, stay)
        idx = message_box.run(d)
        if dont is not None and dont.isChecked() and idx is not None:
            if session_check:
                session_check[1]()   # the caller decides which answer can be remembered
            else:
                self.settings.setValue(dont_ask_setting, "true")
        return idx

    def _guard_stream_switch(self, url: str, title: str) -> bool:
        """The docked player about to play *url*, from any way in (a zap,
        the phone remote, Home Assistant...): the recordings' question
        first and what its answer asks done, then the box's tuners
        (mw_connections) on the connections as they are then. True to go
        on."""
        if not self._guard_rec_switch(url, title):
            return False
        tuner_ok = getattr(self, "_tuner_ok", None)
        if not (tuner_ok is None or tuner_ok(url)):
            return False
        # A download on the account gives way before the player's connection
        # opens (mw_downloads) - it never stops the playback.
        dl = getattr(self, "_dl_before_play", None)
        return dl is None or dl(url)

    def _guard_stream_ask(self, url: str, title: str) -> Callable[[], None] | None:
        """The stream switch's guards asked, nothing done yet (the home
        server's gate asks before the server, mw_home_watch): None when the
        play is not to go on, else what their answers ask - a recording
        stopped or carried on over a connection of its own, a download
        giving way - to be done once the play really goes ahead. The box's
        tuners are asked on the connections as that answer leaves them
        (``_uses_after``), as ``_guard_stream_switch`` asks them once it is
        done."""
        rec = self._guard_rec_ask(url, title)
        if rec is None:
            return None
        tuner_ok = getattr(self, "_tuner_ok", None)
        if tuner_ok is not None:
            p = getattr(self, "player", None)
            if not (p is not None and url and url == getattr(p, "current_url", None)):
                uses = [u for u in self._conn_uses(free_player=True) if u.kind != "cast"]
                if not tuner_ok(url, self._uses_after(rec, uses)):
                    return None

        def apply() -> None:
            rec()
            # A download on the account gives way before the player's
            # connection opens (mw_downloads) - it never stops the playback.
            dl = getattr(self, "_dl_before_play", None)
            if dl is not None:
                dl(url)
        return apply

    def _uses_after(self, answer: Any, uses: list[Use]) -> list[Use]:
        """The app's connections *uses* (the player's counted as gone) as
        a recording guard's *answer* leaves them once it is done: the
        recording the player's buffer holds stopped, the recordings over
        their own connection stopped, one carried on over a new one."""
        if not isinstance(answer, _RecAnswer):
            return list(uses)
        out = list(uses)

        def drop(kind: str, url: str, source: str | None = None) -> None:
            for i, u in enumerate(out):
                if u.kind == kind and u.url == url and (source is None or u.source == source):
                    del out[i]
                    return
        if answer.inplayer:
            dvr = getattr(getattr(self, "player", None), "_dvr", None)
            if dvr is not None:
                drop("buffer", str(getattr(dvr, "url", "") or ""))
        for j in answer.stops:
            drop("recording", str(j.get("url") or ""), str(j.get("source") or ""))
        if answer.opens is not None:
            out.append(Use("recording", str(answer.opens.get("source") or ""),
                           str(answer.opens.get("url") or "")))
        return out

    def _guard_rec_switch(self, url: str, title: str) -> bool:
        act = self._guard_rec_ask(url, title)
        if act is None:
            return False
        act()
        return True

    def _guard_rec_ask(self, url: str, title: str) -> Callable[[], None] | None:
        """The recordings' question for *url*: None not to go on, else what
        the answer asks, to be done once the play goes ahead."""
        def nothing() -> None:
            pass
        # A file takes no connection: the recording goes on beside it
        # (_play_prepare) - but for one that cannot, asked about.
        if not url or (stream_address.is_file(str(url)) and not any(
                j.get("inplayer") and j["status"] == "recording" and not self.rec.may_keep(j)
                for j in self.rec.jobs)):
            return nothing
        active = [j for j in self.rec.jobs if j["status"] == "recording"]
        if not active:
            self._multi_stream_ok = False       # the next recording asks for itself
        # Back to a channel recorded in the background from its rewind
        # buffer: that buffer is still streaming, so watching it again
        # takes no other connection.
        active = [j for j in active
                  if not (j.get("background") and j.get("url") == url)]
        if not active:
            return nothing
        inplayer = [j for j in active if j.get("inplayer")]
        if not inplayer and getattr(self, "_multi_stream_ok", False):
            return nothing
        if inplayer:
            if self.player and url == self.player.current_url:
                return nothing
            j = inplayer[0]
            if self.rec.buffer_recording(j):
                return self._guard_buffer_ask(j, title)
            can_cont = bool(j.get("url"))
            options = [(tr("rec_guard_stop_switch"), "danger")]
            if can_cont:
                options.append((tr("rec_guard_switch_keep"), "normal"))
            options.append((tr("rec_guard_keep_watching"), "primary"))
            # Going on over a new connection: the recording's own and the
            # new channel's, where the player had one.
            over = self._one_more_over() if can_cont else None
            idx = self._choice_dialog(
                tr("rec_guard_title"),
                self._with_conn_warning(
                    tr("rec_guard_inplayer_body", recording=j["title"], target=title), over),
                options)
            if idx == 0:
                return _RecAnswer(lambda: self.rec.finish_all_inplayer("stopped"),
                                  inplayer=True)
            if can_cont and idx == 1:
                def go_on() -> None:
                    self.rec.finish_all_inplayer(
                        "continued over a new connection")
                    # Its source as the one in the player kept it: its count,
                    # the VPN guard's rule and its route.
                    self.rec.add_job(j["url"],
                                     tr("rec_continued_title", title=j["title"]),
                                     time.time(), j.get("stop"),
                                     icon=j.get("stream_icon"),
                                     channel=j.get("channel") or "",
                                     extra=self._rec_source_of(j))
                    self._multi_stream_ok = True
                return _RecAnswer(go_on, inplayer=True,
                                  opens={"url": j["url"],
                                         "source": self._rec_source_of(j).get("source", "")})
            return None
        j = active[0]
        idx = self._choice_dialog(
            tr("rec_guard_title"),
            self._with_conn_warning(
                tr("rec_guard_separate_body", recording=j["title"], target=title),
                self._one_more_over(free_player=True)),
            [(tr("rec_guard_watch_recorded"), "primary"),
             (tr("rec_guard_stop_switch"), "danger"),
             (tr("rec_guard_play_anyway"), "normal"),
             (tr("common_cancel"), "normal")])
        if idx == 0:
            self._watch_recording_file(j)
            return None
        if idx == 1:
            def stop_all() -> None:
                for k in active:
                    self.rec.cancel(k["id"])
            return _RecAnswer(stop_all, stops=tuple(active))
        if idx == 2:
            def anyway() -> None:
                self._multi_stream_ok = True
            return anyway
        return None

    def _watch_recording_file(self, j: dict, _tries: int = 0) -> None:
        # A just-started recording's file is created a beat after the job flips
        # to "recording": the recorder has to open the output and write the first
        # bytes. Picking "Watch the recorded channel" right then found no file
        # and silently gave up (the "doesn't start playing" report). Poll
        # briefly for the file to gain some data, then start playback - j is the
        # live job dict, so j["path"] fills in as the recorder sets it.
        path = j.get("path")
        if path and os.path.exists(path) and os.path.getsize(path) > 0:
            self._start_playback(
                path, tr("rec_recording_title", title=j["title"]), None,
                path, "recording", record=False)
            return
        if _tries < 20:                       # ~10 s at 500 ms steps
            QTimer.singleShot(
                500, lambda: self._watch_recording_file(j, _tries + 1))
            return
        message_box.information(
            self, tr("rec_status_recording"),
            tr("msg_rec_file_not_ready"))

    def _rec_indicator_menu(self) -> None:
        m = QMenu(self)
        active = [j for j in self.rec.jobs if j["status"] == "recording"]
        for j in active:
            since = datetime.fromtimestamp(j["start"]).strftime("%H:%M")
            m.addAction(
                tr("rec_stop_named_since", title=j['title'], since=since),
                lambda jid=j["id"]: self.rec.cancel(jid))
        # What this window records on the server (mw_rec_now_server).
        live = getattr(self, "_rnow_live", None)
        there = live() if callable(live) else []
        for j in there:
            since = datetime.fromtimestamp(j["start"]).strftime("%H:%M")
            m.addAction(
                tr("rec_stop_named_since", title=j["title"], since=since)
                + f" · {tr('rec_where_server')}",
                lambda jid=j["id"]: self._rnow_stop(jid))
        active = active + there
        if active:
            m.addSeparator()
        m.addAction(tr("rec_open_recordings"),
                    lambda: self.switch_mode("rec"))
        m.exec(self.rec_indicator.mapToGlobal(
            self.rec_indicator.rect().bottomLeft()))

    def _sync_player_buttons(self) -> None:
        if not self.player:
            return
        it = self._playing_item
        live = bool(it) and it.get("stream_id") is not None
        ts = live and self._timeshift_days(it) > 0
        for b in (self.player.ts_btn, self.player.fs_ts_btn):
            b.setVisible(ts)
        for b in (self.player.rec_btn, self.player.fs_rec_btn):
            b.setVisible(live)
        # The volume takes the room they leave.
        fit = getattr(self.player, "_relayout_controls", None)
        if fit is not None:
            fit()

    def _player_timeshift_menu(self, anchor) -> None:
        it = self._playing_item
        if not it or not self._timeshift_days(it):
            return
        # Parent to the anchor's window: in the mirror pop-out the control bar
        # lives in another top-level window, and on Wayland a popup can't be
        # placed over a window it doesn't belong to (the menu never showed).
        m = QMenu(anchor.window())
        self._build_timeshift_menu(m, it)
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _player_record_menu(self, anchor) -> None:
        it = self._playing_item
        if not it or it.get("stream_id") is None:
            return
        m = QMenu(anchor.window())   # see _player_timeshift_menu
        self._build_record_menu(m, it, from_player=True)
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _rec_warn(self, title: str, text: str) -> None:
        """A recording that cannot start, said - on the phone remote when it
        asked (mw_phone), never a box left on this screen for nobody; in TV
        mode as TV mode asks (mw_tv's _tv_tell)."""
        ask = getattr(self, "_phone_ask_hook", None)
        if ask is not None:
            ask.note(text)
            return
        tell = getattr(self, "_tv_tell", None)
        if getattr(self, "_tv_on", False) and callable(tell):
            tell(title, text)
            return
        message_box.warning(self, title, text)

    def _recorder_ready(self) -> bool:
        if self.rec.recorder()[1]:
            return True
        self._rec_warn(tr("rec_status_recording"), tr("rec_recorder_missing"))
        return False

    @staticmethod
    def _fmt_gb(n: int) -> str:
        return f"{n / 10**9:.1f} GB"

    def _within_storage_cap(self) -> bool:
        """False (and warns) when the recordings folder has hit the user's
        total size limit, so no new recording is started."""
        if not self.rec.total_cap_exceeded():
            return True
        self._rec_warn(tr("rec_cap_title"),
                       tr("rec_cap_reached",
                          used=self._fmt_gb(self.rec.folder_used_bytes()),
                          cap=self._fmt_gb(self.rec.total_cap_bytes())))
        return False

    def _one_more_over(self, free_player: bool = False):
        """core/connections.py's Verdict when one more connection would go
        over the account's limit (*free_player*: the player lets its
        stream go first) - None when not, or not known."""
        check = getattr(self, "_conn_verdict", None)
        uses = getattr(self, "_conn_uses", None)
        if check is None or uses is None:
            return None
        # A cast ends as the docked player starts (mw_cast), and never runs
        # next to a busy player: it is not one of the rest here.
        return check([u for u in uses(free_player=free_player) if u.kind != "cast"])

    def _with_conn_warning(self, body: str, verdict) -> str:
        add = getattr(self, "_conn_with_warning", None)
        return add(body, verdict) if add is not None and verdict is not None else body

    def _rec_playback_stopped(self) -> None:
        """The person's own Stop: a recording with an end time goes on."""
        self._rec_goes_on(self.rec.playback_stopped())

    def _rec_goes_on(self, titles: list[str]) -> None:
        for title in titles:
            # What plays next is a stream more: asked about again.
            self._multi_stream_ok = False
            self._show_toast(tr("rec_goes_on", title=title), 5000)

    def _rec_let_go(self) -> None:
        """What plays is about to stop for its connection's sake (another
        window, another device, offline): the recordings of it end with it."""
        self.rec.finish_all_inplayer("playback stopped")

    def _guard_buffer_ask(self, j: dict, title: str) -> Callable[[], None] | None:
        """Another channel, while the one on screen is recorded from its
        rewind buffer: stop, or let the recording go on in the background -
        its buffer keeps its connection, the new channel takes another. With
        an account that allows one connection, only stopping is offered.
        None not to go on, else what the answer asks."""
        # The person's own limit first (mw_connections), else the client's.
        limit = getattr(self, "_conn_limit", None)
        one = (limit() if callable(limit)
               else getattr(self.client, "max_connections", None)) == 1
        options = [(tr("rec_guard_stop_switch"), "danger")]
        if not one:
            options.append((tr("rec_guard_buffer_keep"), "normal"))
        options.append((tr("rec_guard_keep_watching"), "primary"))
        # The buffer goes on streaming for the recording; the new channel
        # takes one more.
        idx = self._choice_dialog(
            tr("rec_guard_title"),
            self._with_conn_warning(
                tr("rec_guard_buffer_one_body" if one else "rec_guard_buffer_body",
                   recording=j["title"], target=title),
                None if one else self._one_more_over()),
            options)
        if idx == 0:
            return _RecAnswer(lambda: self.rec.finish_all_inplayer("stopped"), inplayer=True)
        if not one and idx == 1:
            def keep() -> None:
                self.rec.keep_in_background(j["id"])
                self._multi_stream_ok = True
            return keep
        return None

    def _build_record_menu(self, rec_menu, it, *, from_player: bool = False) -> None:
        source_of = self._rec_player_source if from_player else self._rec_source
        source = source_of().get("source", "")

        def now(minutes: int | None) -> None:
            # A menu can stay open across a source change or a zap.
            if source != source_of().get("source", ""):
                return
            if from_player and it is not self._playing_item:
                return
            self._record_now(it, minutes, source=source)

        active = [j for j in self.rec.jobs if j["status"] == "recording"]
        for j in active:
            rec_menu.addAction(
                "■ " + tr("rec_stop_recording") + f": {j['title']}",
                lambda jid=j["id"]: self.rec.cancel(jid))
        # What this window records on the server (mw_rec_now_server).
        live = getattr(self, "_rnow_live", None)
        for j in live() if callable(live) else []:
            active.append(j)
            rec_menu.addAction(
                "■ " + tr("rec_stop_recording") + f": {j['title']} · {tr('rec_where_server')}",
                lambda jid=j["id"]: self._rnow_stop(jid))
        if active:
            rec_menu.addSeparator()
        # Where Record now records, where the server may (mw_rec_now_server).
        where = getattr(self, "_rnow_menu", None)
        if callable(where):
            where(rec_menu, it, source=source)
        rec_menu.addAction(tr("rec_record_now_until_stopped"),
                           lambda: now(None))
        for dur_key, mins in (("dur_30min", 30), ("dur_1h", 60),
                              ("dur_2h", 120), ("dur_4h", 240)):
            rec_menu.addAction(
                tr("rec_record_now_duration", duration=tr(dur_key)),
                lambda mins=mins: now(mins))
        rec_menu.addSeparator()
        # Paired with a server at home that serves this source: it records
        # what is scheduled, first in the menu (mw_home_server).
        takes = getattr(self, "_hs_takes", None)
        if callable(takes) and takes(str(self._rec_source().get("source") or "")):
            rec_menu.addAction(tr("hs_rec_on_server"),
                               lambda: self._schedule_recording(it, on_server=True))
        rec_menu.addAction(tr("rec_schedule_recording"),
                           lambda: self._schedule_recording(it))
        rec_menu.addAction(tr("rec_manage_scheduled"),
                           lambda: self._show_scheduled_manager())
        cap_menu = submenu(rec_menu, tr("rec_size_limit_session"))
        current = self.rec.session_cap
        presets = ((tr("rec_cap_from_settings"), None),
                   (tr("rec_cap_no_limit"), 0),
                   ("250 MB", 250 * 10**6),
                   ("500 MB", 500 * 10**6),
                   ("1 GB", 10**9), ("2 GB", 2 * 10**9),
                   ("5 GB", 5 * 10**9),
                   ("10 GB", 10 * 10**9),
                   ("50 GB", 50 * 10**9),
                   ("100 GB", 100 * 10**9))
        for label, cap in presets:
            act = cap_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(cap == current)
            act.triggered.connect(
                lambda _c, cap=cap: setattr(
                    self.rec, "session_cap", cap))
        cap_menu.addSeparator()
        known_caps = {cap for _label, cap in presets}
        custom_label = tr("rec_cap_custom")
        if current and current not in known_caps:
            custom_label = tr("rec_cap_custom_current",
                              size=format_size(current))
        custom_act = cap_menu.addAction(custom_label)
        custom_act.setCheckable(True)
        custom_act.setChecked(bool(current) and current not in known_caps)
        custom_act.triggered.connect(self._set_custom_rec_cap)

    def _set_custom_rec_cap(self) -> None:
        d = QDialog(self)
        d.setWindowTitle(tr("rec_custom_size_title"))
        d.setMinimumWidth(320)
        f = QFormLayout(d)
        f.setSpacing(10)
        row = QHBoxLayout()
        val_edit = QLineEdit()
        val_edit.setPlaceholderText(tr("size_value_placeholder"))
        val_edit.setAccessibleName(tr("rec_stop_recording_at"))
        unit_box = self._combo(
            [("MB", "MB"), ("GB", "GB"), ("TB", "TB")], "GB")
        unit_box.setAccessibleName(tr("label_size"))
        row.addWidget(val_edit)
        row.addWidget(unit_box)
        f.addRow(tr("rec_stop_recording_at"), row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        for b in buttons.buttons():
            b.setIcon(QIcon())
        buttons.accepted.connect(d.accept)
        buttons.rejected.connect(d.reject)
        f.addRow(buttons)
        if not d.exec():
            return
        try:
            val = float(val_edit.text().strip().replace(",", "."))
        except ValueError:
            return
        if val <= 0:
            return
        mult = {"MB": 10**6, "GB": 10**9, "TB": 10**12}[unit_box.currentData()]
        self.rec.session_cap = int(val * mult)

    def _rec_source(self) -> dict:
        """What a recording keeps of the source it is from: its id and its
        kind (the VPN guard's rule, and the address asked for at start,
        read them). {} without a source."""
        store = getattr(self, "playlist_store", None)
        pl = store.active() if store is not None else None
        if not pl:
            return {}
        return {"source": str(pl.get("id") or ""),
                "source_kind": str(pl.get("kind") or "xtream")}

    def _rec_player_source(self) -> dict:
        """What a recording of the player's own stream keeps of its source,
        as _rec_source does: the source it plays from (failover's, the
        Search page's, or one switched away from since it started)."""
        mine = getattr(self, "_conn_player_source", None)
        if not callable(mine):
            return self._rec_source()
        pid = str(mine() or "")
        store = getattr(self, "playlist_store", None)
        pl = store.get(pid) if store is not None and pid else None
        if not pl:
            return {}
        return {"source": pid, "source_kind": str(pl.get("kind") or "xtream")}

    @staticmethod
    def _rec_source_of(job: dict) -> dict:
        """The source a recording keeps (_rec_source), copied from *job*."""
        return {k: job[k] for k in ("source", "source_kind") if job.get(k)}

    def _rec_extra(self, ch: dict, later: bool | None = None) -> dict:
        """What a recording of channel *ch* keeps besides its address: its
        source and - from a client whose links are short-lived (a portal),
        *later* - what asking for the address when it starts takes."""
        from .mw_series import links_later
        out: dict = self._rec_source()
        if later is None:
            later = links_later(self.client)
        if later and ch.get("stream_id") is not None:
            out[RecordingManager.LATER] = {"source": out.get("source", ""),
                                           "stream_id": ch["stream_id"]}
        return out

    def _scheduled_address(self, ch: dict) -> tuple[str, dict]:
        """(address, extra) for a recording of *ch* that starts later: no
        address yet from a portal - its link would be long dead by then, and
        asking for it here is a create_link on the window's thread - but
        what asking for it at the start takes."""
        extra = self._rec_extra(ch)
        if RecordingManager.LATER in extra:
            return "", extra
        return self.client.live_url(ch["stream_id"], "ts") or "", extra

    def _rec_address_for(self, job: dict):
        """(window's thread) RecordingManager.address_for: how a recording
        that asks for its address as it starts gets it - a function the
        recorder runs off this thread - or None when its source is gone."""
        if rec_target.guarded(job):
            from ..providers.client import make_client
            return rec_target.address_for(job, self.playlist_store.get(job["source"]), self.settings, make_client)
        later = job.get(RecordingManager.LATER) or {}
        sid = later.get("stream_id")
        if sid is None:
            return None
        pid = str(later.get("source") or "")
        if not pid or pid == self._rec_source().get("source", ""):
            return partial(_live_address, self.client, sid)
        store = getattr(self, "playlist_store", None)
        pl = store.get(pid) if store is not None else None
        if pl is None:
            log.info("record: %s - its source is gone", for_log(job.get("title")))
            return None
        return partial(_source_address, dict(pl), sid)

    # -- a scheduled recording comes due (RecordingManager.may_open) --------------------

    def _rec_may_open(self, j: dict) -> str:
        """A scheduled recording is due and about to open a connection of
        its own: counted as one started by hand is. Its channel playing in
        the player: recorded from it - the rewind buffer, else the player's
        stream - no second connection. Room on the account (a known limit
        with room, or nothing of the app's on it) or the person's go ahead:
        opened. Otherwise held - never a second connection silently: it
        waits for room, and a note says so, with Record anyway."""
        if rec_target.guarded(j):
            from . import source_capacity
            if source_capacity.available(self, str(j.get("source") or ""), booking=j):
                return RecordingManager.OPEN
            return RecordingManager.HOLD
        if self._rec_plays(j):
            over = self._rec_player_buffer_over()
            if over and self._auto_reconnect_live() \
                    and time.monotonic() - j.setdefault("_buffer_over", time.monotonic()) \
                    < REC_BUFFER_BACK_S:
                # Its buffer lost its connection and the player, still
                # showing what it holds, opens the channel again itself: the
                # recording waits quietly to be made from that one.
                return RecordingManager.HOLD
            if not over:
                j.pop("_buffer_over", None)
                if self._rec_ride(j):
                    return RecordingManager.RIDE
        ride_server = getattr(self, "_rec_ride_server", None)
        if callable(ride_server) and ride_server(j):
            return RecordingManager.RIDE    # what a device watches through server mode
        if j.get("_go_ahead"):
            self._rec_dl_room(j)
            return RecordingManager.OPEN
        why = self._rec_held_why(j)
        pending = getattr(self, "_hsw_counts_pending", None)
        if callable(pending):
            before = getattr(self, "_hsw_counts", None)
            if pending(str(j.get("source") or "") or None):
                # The paired home server's counts are on their way (asked
                # just now): it waits for them quietly - their answer ticks
                # the recorder again (mw_home_watch) - never opening on what
                # was at hand while another device may hold the connection.
                # A wait not said yet is said once it ends in a real hold.
                if not j.get("_held"):
                    j["_hsw_wait"] = True
                return RecordingManager.HOLD
            if getattr(self, "_hsw_counts", None) is not before:
                why = self._rec_held_why(j)     # they came meanwhile: judged by them
        if why is None:
            j.pop("_hsw_wait", None)
            j.pop("_hsw_idle_since", None)
            self._rec_dl_room(j)
            return RecordingManager.OPEN
        idle_wait = getattr(self, "_hsw_idle_wait", None)
        if callable(idle_wait) and idle_wait(j):
            # Held only by the home server's channels nobody watches, let go
            # within moments (a Stop's grace): it waits for them quietly - a
            # wait not said yet is said once it ends in a real hold.
            if not j.get("_held"):
                j["_hsw_wait"] = True
            return RecordingManager.HOLD
        if j.get("_yielding"):
            # One of a lower priority gives its connection first
            # (core/rec_priority.py): nothing stopped here, nothing said - a
            # quiet wait before it still said once it is held after all.
            return RecordingManager.HOLD
        win = self._rec_win(j, why)
        if win is not None:
            j.pop("_hsw_wait", None)
            return win
        quiet = bool(j.pop("_hsw_wait", False))
        if not j.get("_held") or quiet or j.pop("_win_tell", False):
            self._rec_note_held(j)
        return RecordingManager.HOLD

    # -- a full account: the recording wins after 30 s (#52) --------------------------

    def _rec_wait_words(self, j: dict) -> str:
        """What a held recording's row says: waiting for room, or when it
        stops what plays and records (_rec_win)."""
        at = j.get("_wins_at")
        if at is not None and not j.get("_win_over"):
            return tr("rec_wins_row", time=time.strftime("%H:%M:%S", time.localtime(at)))
        if j.get("_held_why") == "priority":
            return tr("rec_held_priority")      # core/rec_priority.HELD
        if j.get("_held_why") == RecordingManager.RETRYING:
            return tr("rec_retry")
        return tr("rec_waiting_room")

    def _rec_win(self, j: dict, why: tuple) -> str | None:
        """A scheduled recording due while every connection the account
        gives the app is taken (a limit known or set - core/connections),
        and what plays here - the player, its buffer, multiview's cells -
        holds the one it would need: asked once, with a deadline of
        REC_WINS_S (_rec_win_ask); no answer, or Record now, and what plays
        stops as Stop stops it (_rec_make_way) and the recording opens its
        connection; Keep watching skips it (RecordingManager.skip). What
        played stays stopped once it is over. HOLD while that runs, OPEN
        once there is room, None where it does not apply - an unknown
        limit, room left that the source keeps its recordings off
        (core/connections.rec_held_alone), a box's tuners, a device or a
        cast holding the room, a recording made from the player: held as
        before, with Record anyway."""
        if j.get("_win_over"):
            return None
        v, t, unknown, *_rest = why
        if "_wins_at" not in j:
            if v is None or t is not None or unknown:
                return None             # not full by the count: held as before
            if any(k.get("inplayer") and k.get("status") == "recording" for k in self.rec.jobs):
                return None             # a recording of what plays: never cut off for another
            if self._rec_held_why(j, give_way=True) is not None:
                return None             # stopping what plays here would make no room
            j["_wins_at"] = time.time() + REC_WINS_S
            log.info("record: %s - every connection taken; what plays stops in %d s "
                     "unless the person keeps watching", for_log(j.get("title")), REC_WINS_S)
            self._rec_win_tell(j)
            QTimer.singleShot(0, partial(self._rec_win_ask, str(j.get("id") or "")))
            return RecordingManager.HOLD
        now = time.time()
        made = j.get("_way_made")
        if made is None:
            if j.get("_win_asking") and not j.get("_win_now"):
                return RecordingManager.HOLD    # its question decides, until its deadline
            if not j.get("_win_now") and now < float(j["_wins_at"]):
                return RecordingManager.HOLD
            # A channel the player reads through the paired home server: the
            # server's word now on another device watching it too - never
            # the one of the countdown's start (mw_home_watch). Not had
            # within REC_SHARED_WAIT_S, it is held and said with Record
            # anyway, decided still once the word comes within REC_WAY_S more
            # (D-L5); after that it is counted as kept.
            fresh = getattr(self, "_hsw_shared_now", None)
            if callable(fresh) and not fresh(str(j.get("source") or "") or None):
                mono = time.monotonic()
                waited = mono - float(j.setdefault("_win_shared_at", mono))
                if waited < REC_SHARED_WAIT_S:
                    return RecordingManager.HOLD
                if waited < REC_SHARED_WAIT_S + REC_WAY_S:
                    if not j.get("_win_unknown"):
                        j["_win_unknown"] = j["_win_tell"] = True     # said once
                    return None
            if self._rec_held_why(j, give_way=True) is not None:
                # Stopping what plays would make no room - a channel another
                # device watches too stays there: held, and said, as before.
                j["_win_over"] = j["_win_tell"] = True
                log.info("record: %s - stopping what plays would make no room: it waits",
                         for_log(j.get("title")))
                return None
            j["_way_made"] = now
            self._rec_make_way(j)
            if self._rec_held_why(j) is None:
                self._rec_dl_room(j)
                log.info("record: %s - what played stopped, recording", for_log(j.get("title")))
                return RecordingManager.OPEN
            QTimer.singleShot(1000, self.rec.tick)  # the stream lets go a moment later
            return RecordingManager.HOLD
        if now - float(made) < REC_WAY_S:
            return RecordingManager.HOLD
        j["_win_over"] = j["_win_tell"] = True
        log.info("record: %s - still no room once what played stopped: it waits",
                 for_log(j.get("title")))
        return None

    def _rec_win_words(self, j: dict) -> str:
        at = time.strftime("%H:%M:%S", time.localtime(float(j.get("_wins_at") or time.time())))
        return tr("rec_wins_body", title=str(j.get("title") or ""), time=at)

    def _rec_win_tell(self, j: dict) -> None:
        """Said where nobody may be at the computer's question: the status
        line, the picture's corner in full screen, the phone remote's page
        (its Recordings offer both answers)."""
        text = self._rec_win_words(j)
        self._flash_status("● " + text, int(REC_WINS_S * 1000))
        p = getattr(self, "player", None)
        if getattr(self, "_player_fs", False) and p:
            p.set_overlay_info(text)
        self._phone_notice = (text, time.monotonic() + REC_WINS_S,
                              getattr(p, "current_url", None))

    def _rec_win_ask(self, job_id: str) -> None:
        """The question, until the recording's deadline: Record now (the
        default) or Keep watching. Closed with no answer before then, the
        countdown goes on."""
        j = next((k for k in self.rec.jobs if k.get("id") == job_id), None)
        if j is None or j.get("status") != "scheduled" or "_wins_at" not in j:
            return
        until = float(j["_wins_at"])
        j["_win_asking"] = True
        try:
            idx = self._choice_dialog(
                tr("rec_wins_title"), self._rec_win_words(j),
                [(tr("rec_wins_now"), "primary"), (tr("rec_wins_keep"), "normal")],
                until=until, stay=lambda: (j.get("status") == "scheduled" and "_wins_at" in j
                                           and "_way_made" not in j and not j.get("_win_over")))
        finally:
            j.pop("_win_asking", None)
        if j.get("status") != "scheduled" or "_way_made" in j or j.get("_win_over"):
            return
        if idx == 1:
            self._rec_keep_watching(job_id)
        elif idx == 0 or time.time() >= until - 0.5:
            self._rec_win_now(job_id)
        else:
            self.rec.tick()             # closed early: its deadline still holds

    def _rec_win_now(self, job_id: str) -> bool:
        """Record now - the question's, the phone's: what plays stops at
        once, not at the deadline."""
        j = next((k for k in self.rec.jobs if k.get("id") == job_id), None)
        if (j is None or j.get("status") != "scheduled" or "_wins_at" not in j
                or j.get("_win_over")):
            return False
        log.info("record: %s - record now: the person said so", for_log(j.get("title")))
        j["_win_now"] = True
        self.rec.tick()
        return True

    def _rec_keep_watching(self, job_id: str) -> bool:
        """Keep watching: the recording is skipped, its row says why."""
        j = next((k for k in self.rec.jobs if k.get("id") == job_id), None)
        if j is None or "_wins_at" not in j or "_way_made" in j:
            return False
        if not self.rec.skip(job_id):
            return False
        hub_of(self).post(tr("rec_skipped", title=str(j.get("title") or "")), ms=6000)
        self._phone_notice = None
        return True

    def _rec_make_way(self, j: dict) -> None:
        """What plays here on recording *j*'s account stopped for it: the
        player as its Stop button stops it (the recording of it, the
        scrobbles and the wake lock end with it), multiview closed when a
        cell plays from that account. Nothing started again afterwards."""
        try:
            listed, key = self._conn_by_account(self._conn_uses(),
                                                str(j.get("source") or "") or self._conn_source())
        except Exception as e:
            log.debug("record: what plays not counted: %s", e)
            return
        kinds = {u.kind for u in listed if not u.source or u.source == key}
        p = getattr(self, "player", None)
        # A channel the player reads through the paired home server is on
        # the account too (counted as the server's, "home").
        through = getattr(self, "_hsw_player_on", None)
        home = callable(through) and through(key)
        if (kinds & {"player", "buffer"} or home) and p is not None \
                and getattr(p, "current_url", None):
            log.info("record: %s - the player stopped for it", for_log(j.get("title")))
            self._rec_let_go()
            # Handed over: the server's channel let go at once (mw_home_watch).
            hand = getattr(self, "_hsw_hand_over", None)
            if callable(hand):
                hand(p.stop_btn.click)
            else:
                p.stop_btn.click()
        if "multiview" in kinds and getattr(self, "_multiview_win", None) is not None:
            log.info("record: %s - multiview closed for it", for_log(j.get("title")))
            self._close_multiview()

    def _rec_dl_room(self, j: dict) -> None:
        """A recording about to open its own connection: a download on its
        account gives way first (mw_downloads) - a recording never waits for
        one."""
        room = getattr(self, "_dl_make_room", None)
        if callable(room):
            room(str(j.get("source") or ""))

    def _rec_plays(self, j: dict) -> bool:
        """Whether recording *j*'s channel is what the docked player plays
        now: live, from the same source, not given up on - by its stream id
        there, or its address."""
        p = getattr(self, "player", None)
        if (p is None or not getattr(p, "current_url", None)
                or getattr(self, "_playing_group", None) != "live"
                or getattr(self, "_playing_catchup", False)):
            return False                # an archive's stream is not what airs now
        dead = getattr(self, "_conn_player_dead", None)
        if callable(dead) and dead(p):
            return False
        mine = str(self._rec_player_source().get("source") or "")
        theirs = str(j.get("source") or "")
        if mine and theirs and mine != theirs:
            return False                # one stream id names another channel there
        lp = getattr(self, "_last_playback", None) or {}
        url = str(j.get("url") or "")
        if url and url in (str(lp.get("url") or ""), str(p.current_url or "")):
            return True
        sid = j.get("stream_key") or (j.get(RecordingManager.LATER) or {}).get("stream_id")
        row_of = getattr(self, "_failover_row_for", None)
        row = (row_of(getattr(self, "_playing_key", None)) if callable(row_of) else None) \
            or getattr(self, "_playing_item", None) or {}
        playing = row.get("stream_id")
        return sid not in (None, "") and playing is not None and str(playing) == str(sid)

    def _rec_player_buffer_over(self) -> bool:
        """The player reads a rewind buffer whose connection is over: what
        it still shows is the past, nothing to record from."""
        dvr = getattr(getattr(self, "player", None), "_dvr", None)
        return getattr(dvr, "state", "") in ("failed", "stopped")

    def _rec_ride(self, j: dict) -> bool:
        """Record *j* from what the player plays (as a recording started by
        hand on the channel watched is): its rewind buffer from the
        recording's start, as far back as the buffer holds - else the
        player's own stream. True when it does."""
        p = self.player
        session = getattr(p, "_dvr", None)
        buffered = session is not None and bool(getattr(session, "streaming", False))
        if not buffered and any(k.get("inplayer") and k.get("status") == "recording"
                                and k.get("recorder") is None for k in self.rec.jobs):
            return False                # the player records one file of its stream at a time
        try:
            path = self.rec.reserve_path(str(j.get("title") or ""), j.get("folder") or "",
                                       j.get("channel") or "")
        except OSError as e:
            log.info("record: %s not from the player: %s", for_log(j.get("title")), e)
            return False
        recorder = None
        if buffered:
            try:
                span = session.span()
                lead = float(getattr(session, "KEY_LEAD", 0.0))
                # Carried on from a window that closed: where that one left off.
                carried = RecordingManager.carried_from(j)
                begin = carried if carried is not None else float(j.get("start") or 0.0)
                since = (max(begin, float(span[0]) + lead) if span else None)
                recorder = session.record(path, since)
            except Exception as e:
                log.info("record: not from the rewind buffer (%s)", e)
                recorder = None
        if recorder is None:
            if not p.start_stream_record(path):
                RecordingManager._drop_empty(path)
                return False
            take = getattr(p, "take_buffer_recorder", None)
            recorder = take() if callable(take) else None
        lp = getattr(self, "_last_playback", None) or {}
        self.rec.ride_player(j, path, recorder, url=str(lp.get("url") or ""))
        stop = j.get("stop")
        length = (tr("rec_until_stopped") if stop is None
                  else tr("rec_for_minutes", n=max(1, int((float(stop) - time.time()) // 60))))
        hub_of(self).post("● " + tr("rec_started_inplayer", title=j.get("title") or "",
                                     length=length), ms=6000)
        return True

    def _rec_held_why(self, j: dict, give_way: bool = False,
                      wait: bool = False) -> tuple | None:
        """Why recording *j* over a connection of its own would be one too
        many now - (the account's Verdict or None, the box's tuners' Verdict
        or None, whether the account's limit is unknown while the app holds
        a connection to it already, whether its source keeps its recordings
        off another connection - core/connections.rec_held_alone) - or None
        when there is room. *give_way*: as it would be once what plays here
        - the player and multiview - let go (_rec_win). *wait*: the paired
        home server's counts waited for a moment when old (Record anyway, a
        click) - never from the recorder's tick, which takes what is at hand."""
        uses_of = getattr(self, "_conn_uses", None)
        by_account = getattr(self, "_conn_by_account", None)
        if not callable(uses_of) or not callable(by_account):
            return None
        url = str(j.get("url") or "")
        if url and not connections.is_network(url):
            return None                 # a file of this computer's
        src = str(j.get("source") or "") or self._conn_source()
        counts_now = getattr(self, "_hsw_counts_now", None)
        # The paired server's counts (mw_home_watch); waited for and not had:
        # not known, asked as an unknown limit is (never from the tick).
        late = callable(counts_now) and counts_now(src, wait=wait) is True
        try:
            self._conn_seen()
            uses = (list(uses_of()) if not give_way else
                    [u for u in uses_of(free_player=True) if u.kind != "multiview"])
            # Recordings being given their address open theirs a moment later.
            uses += [Use("recording", str(k.get("source") or ""))
                     for k in self.rec.jobs if k is not j
                     and k.get("status") == "scheduled" and k.get("_asking") is not None]
            # Server mode's channels: those nobody watches give way, those a
            # device watches are taken - it waits rather than cut one off.
            watched = getattr(self, "_server_watched_uses", None)
            if callable(watched):
                uses += watched(uses, src)
            listed, key = by_account(uses, src)
            own = connections.own_count(listed, key)
            cap = self._conn_cap(key)
            v = self._conn_ledger().check(key, listed, 1, limit=cap) if cap else None
        except Exception as e:
            log.debug("record: the connections not counted: %s", e)
            return None, None, True, False
        tuner = getattr(self, "_tuner_verdict", None)
        t = tuner(url, uses) if url and callable(tuner) else None
        unknown = not cap and own > 0 or late and v is None
        alone = v is None and connections.rec_held_alone(self._rec_more(src), own, cap)
        if v is None and t is None and not unknown and not alone:
            return None
        return v, t, unknown, alone

    def _rec_more(self, source: str) -> bool:
        """Whether *source*'s recordings may open another connection to its
        account (its page's switch, core/connections.rec_more)."""
        store = getattr(self, "playlist_store", None)
        try:
            pl = store.get(source) if store is not None and source else None
        except Exception:
            pl = None
        return connections.rec_more((pl or {}).get("options"))

    def _rec_note_held(self, j: dict) -> None:
        """Said once as recording *j* starts to wait: a note that offers to
        record anyway (_rec_go_ahead), the status line, the picture's corner
        in full screen; the Recordings list says it on its row."""
        title = str(j.get("title") or "")
        self._flash_status("● " + title + "  —  " + tr("rec_waiting_room"), 8000)
        toast = getattr(self, "_show_action_toast", None)
        jid = str(j.get("id") or "")
        if callable(toast) and j.get(BY_HAND):
            # Asked for just now (Record now): a card over the line, not a
            # count on the bell - the person is there, and waits to see it go.
            # Taken away once it records, ends or is cancelled.
            toast(tr("rec_held_now", title=title), 0,
                  partial(self._rec_go_ahead, jid), label=tr("rec_record_anyway"),
                  decide=True, key=f"rec_held:{jid}")
            self.__dict__.setdefault("_rec_held_cards", set()).add(jid)
        elif callable(toast):
            toast(tr("rec_held", title=title) + "\n" + tr("rec_held_click"), 15000,
                  partial(self._rec_go_ahead, jid))
        if getattr(self, "_player_fs", False) and self.player:
            self.player.set_overlay_info(title + "  —  " + tr("rec_waiting_room"))

    def _rec_held_cards_settle(self) -> None:
        """The cards of held Record now recordings (_rec_note_held) taken
        away once theirs is no longer waiting: recording, over, cancelled."""
        cards = self.__dict__.get("_rec_held_cards")
        if not cards:
            return
        waiting = {str(k.get("id") or "") for k in self.rec.jobs
                   if k.get("status") == "scheduled" and k.get("_held")}
        for jid in [c for c in cards if c not in waiting]:
            cards.discard(jid)
            dismiss = getattr(hub_of(self), "dismiss_key", None)
            if callable(dismiss):
                dismiss(f"rec_held:{jid}")

    def _rec_go_ahead(self, job_id: str) -> None:
        """Record anyway (the note, the row's menu): asked with what is in
        use; a yes opens the recording's own connection now."""
        j = next((k for k in self.rec.jobs if k.get("id") == job_id), None)
        if j is None or j.get("status") != "scheduled" or not j.get("_held"):
            return                      # started, cancelled or over meanwhile
        if j.get("_retry_at") is not None:
            j["_retry_at"] = 0.0        # its stream ended: tried now, not in a moment
        if self._rec_win_now(job_id):
            return                      # about to stop what plays: now, not one more connection
        why = self._rec_held_why(j, wait=True)
        if why is None:
            self.rec.tick()             # room now: it starts as it is
            return
        v, t, unknown, *rest = why
        alone = bool(rest and rest[0])
        parts = [tr("rec_held_what", title=str(j.get("title") or ""))]
        if v is not None:
            parts.append(self._conn_warning(v))
        elif unknown:
            parts.append(tr("conn_test_unknown"))
        elif alone:
            parts.append(tr("rec_held_alone"))
        if t is not None:
            parts.append(self._tuner_warning(t))
        idx = self._choice_dialog(
            tr("conn_title" if v is not None or unknown or alone else "tuner_title"),
            "\n\n".join(parts),
            [(tr("conn_anyway"), "normal"), (tr("rec_held_wait"), "primary")])
        go = idx == 0 and j.get("status") == "scheduled"
        log.info("record: %s - %s", for_log(j.get("title")),
                 "over one more connection: the person said so" if go else "it waits")
        if go:
            j["_go_ahead"] = True
            self.rec.tick()

    def _rec_private_ok(self) -> bool:
        """Watching privately (core/privacy): a recording is a file kept in
        Recordings, with its place in the list, after private viewing ends
        too - asked first, Cancel the default. The phone and TV mode ask it
        as their own (_choice_dialog)."""
        from ..core import privacy
        if not privacy.playing_private():
            return True
        idx = self._choice_dialog(
            tr("rec_private_title"), tr("rec_private_body"),
            [(tr("rec_private_go"), "normal"), (tr("common_cancel"), "primary")])
        log.info("recording: %s while watching privately", "asked and kept" if idx == 0 else "not made")
        return idx == 0

    def _record_now(self, it, minutes, title_override=None, where=None, *,
                    source: str | None = None) -> str | None:
        """Record *it* from now: for *minutes*, or until stopped (None).
        On the paired server, here or both as chosen (mw_rec_now_server;
        *where* HERE: this computer alone) - "server" when it went there
        alone."""
        if it.get("stream_id") is None or not self._lock_may("live", it, self._item_key(it)):
            return None
        if source is None:
            # TV mode and the phone pass the player's exact row. Programme
            # and list actions otherwise belong to the source in use.
            playing = it is getattr(self, "_playing_item", None)
            source = (self._rec_player_source() if playing else self._rec_source()).get("source", "")
        take = getattr(self, "_rnow_take", None)
        if where is None and callable(take) and take(it, minutes, title_override, source=source):
            return "server"
        if not self._within_storage_cap():
            return
        if not self._rec_private_ok():
            return
        title = title_override or self.channel_display_name(it)
        now = time.time()
        stop_ts = None if minutes is None else now + minutes * 60
        length = (tr("rec_until_stopped") if minutes is None
                  else tr("rec_for_minutes", n=minutes))

        # The docked player shows what it plays - or TV mode's page is in
        # front of it, its stream going on behind (mw_tv): its stream either way.
        shows = self.player is not None and (
            self.player.isVisible() or getattr(self, "_tv_holds_picture", lambda: False)())
        watching_this = (
            shows
            and self.playback_mode() == "embedded"
            and _playing_channel(self, it, source))
        if watching_this:
            try:
                path = self.rec.reserve_path(title, channel=self.channel_display_name(it))
            except OSError as e:
                self._rec_warn(tr("rec_status_recording"), str(e))
                return
            if self.player.start_stream_record(path):
                self.rec.add_inplayer_job(
                    title, path, stop_ts,
                    url=self._rec_inplayer_url(it),
                    icon=it.get("stream_icon"),
                    recorder=self.player.take_buffer_recorder(),
                    channel=self.channel_display_name(it),
                    extra=self._rec_player_source())
                hub_of(self).post("● " + tr("rec_started_inplayer",
                                             title=title, length=length), ms=6000)
                return

            RecordingManager._drop_empty(path)

        if source != self._rec_source().get("source", ""):
            return  # the active client cannot switch to or fetch this channel

        # Not the channel currently on screen. If the embedded player is
        # busy with something else, recording this one opens a SECOND
        # connection to the provider (many accounts allow only one), so
        # ask - offer to switch to it and record instead, mirroring the
        # switch-while-recording prompt.
        busy = (shows and self.playback_mode() == "embedded"
                and self._playing_key is not None)
        if busy:
            playing = (self._last_playback or {}).get("title") or ""
            # Recording in the background: a connection of its own next to
            # the player's.
            idx = self._choice_dialog(
                tr("rec_switch_title"),
                self._with_conn_warning(
                    tr("rec_switch_body", playing=playing, target=title),
                    self._one_more_over()),
                [(tr("rec_switch_and_record"), "primary"),
                 (tr("rec_record_background"), "normal"),
                 (tr("common_cancel"), "normal")])
            if source != self._rec_source().get("source", ""):
                return
            if idx == 0:
                self._switch_and_record(it, stop_ts, length)
                return
            if idx != 1:
                return  # cancel / dismissed

        if not self._recorder_ready():
            return
        # A media server opens the channel to give its address, a portal
        # asks create_link: off the window's thread first, as the player's.
        go = partial(self._record_in_background, it, title, now, stop_ts, length)
        later = getattr(self, "_links_later", None)
        if later is not None and later(partial(_window_live, self, it["stream_id"]), go,
                                       key=f"record-{it['stream_id']}"):
            return
        go()

    def _record_in_background(self, it, title: str, now: float, stop_ts, length: str) -> None:
        """A recording of *it* over a connection of its own, from now."""
        url = self.client.live_url(it["stream_id"], "ts")
        # A connection of its own from a box: a tuner of its own too.
        tuner_ok = getattr(self, "_tuner_ok", None)
        if tuner_ok is not None and not tuner_ok(url, self._conn_uses(), "tuner_what_rec"):
            return
        job = self.rec.add_job(url, title, now, stop_ts,
                               icon=it.get("stream_icon"),
                               channel=self.channel_display_name(it),
                               extra=dict(self._rec_source(), **{BY_HAND: True}))
        # Held for want of a free connection (_rec_may_open), or failed at
        # once: its own note said so - a held one on a card with Record
        # anyway -, never "Recording" too, which told of a recording that
        # had not started.
        if isinstance(job, dict) and (job.get("_held") or job.get("status") == "failed"):
            return
        hub_of(self).post("● " + tr("rec_started_to", title=title,
                                     length=length,
                                     folder=self.rec.directory()), ms=6000)

    def _rec_inplayer_url(self, it) -> str:
        """The address a recording of the player's own stream keeps: the
        source's - unless that one is slow to get (a media server would
        open the channel once more for it, a portal ask create_link), or
        what plays is from another source than the one in use (whose
        client would give its own channel of that number): then the one
        the player was given."""
        given = str((getattr(self, "_last_playback", None) or {}).get("url") or "")
        mine = self._rec_player_source().get("source")
        if given and mine and mine != self._rec_source().get("source"):
            return given
        waits = getattr(self, "_link_waits", None)
        if waits is not None and waits(partial(_window_live, self, it["stream_id"])) is not None:
            return given
        return self.client.live_url(it["stream_id"], "ts")

    def _switch_and_record(self, it, stop_ts, length: str) -> None:
        """Switch the embedded player to this channel and record the
        stream we're now watching - one connection, no conflict."""
        # The address first, off the window's thread when it is slow to get:
        # then the player starts the channel at once, and it is what records.
        later = getattr(self, "_links_later", None)
        if later is not None and later(partial(_window_live, self, it["stream_id"]),
                                       partial(self._switch_and_record, it, stop_ts, length)):
            return
        title = self.channel_display_name(it)
        try:
            path = self.rec.reserve_path(title, channel=self.channel_display_name(it))
        except OSError as e:
            message_box.warning(self, tr("rec_status_recording"), str(e))
            return
        source = self._rec_source().get("source", "")
        self.play_live_channel(it)
        # A switch can be declined or deferred. Never attach the recording
        # to the old channel or start a separate connection in that case.
        if not self.player or not _playing_channel(self, it, source):
            RecordingManager._drop_empty(path)
            return
        if self.player.start_stream_record(path):
            self.rec.add_inplayer_job(
                title, path, stop_ts,
                url=self._rec_inplayer_url(it),
                icon=it.get("stream_icon"),
                recorder=self.player.take_buffer_recorder(),
                channel=self.channel_display_name(it),
                extra=self._rec_player_source())
            hub_of(self).post("● " + tr("rec_started_inplayer",
                                         title=title, length=length), ms=6000)
            return
        RecordingManager._drop_empty(path)
        if self._recorder_ready():
            url = self.client.live_url(it["stream_id"], "ts")
            job = self.rec.add_job(url, title, time.time(), stop_ts,
                                   icon=it.get("stream_icon"),
                                   channel=self.channel_display_name(it),
                                   extra=dict(self._rec_source(), **{BY_HAND: True}))
            if isinstance(job, dict) and (job.get("_held") or job.get("status") == "failed"):
                return                  # its own note said so (_record_in_background)
            hub_of(self).post("● " + tr("rec_started_to", title=title,
                                         length=length,
                                         folder=self.rec.directory()), ms=6000)

    def _schedule_recording(self, it, on_server: bool = False) -> None:
        """A recording of *it* at the times asked - on this computer, or
        (*on_server*) on the paired server at home (mw_home_server)."""
        if it.get("stream_id") is None or not (on_server or self._recorder_ready()):
            return
        if not self._lock_may("live", it, self._item_key(it)):
            return
        if not on_server and not self._within_storage_cap():
            return
        if not self._rec_private_ok():
            return
        d = QDialog(self)
        d.setWindowTitle(tr("rec_schedule_recording").rstrip("."))
        d.setMinimumWidth(380)
        f = QFormLayout(d)
        f.setSpacing(10)
        name_edit = QLineEdit(self.channel_display_name(it))
        start_edit = QDateTimeEdit(QDateTime.currentDateTime())
        start_edit.setCalendarPopup(True)
        start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        stop_edit = QDateTimeEdit(
            QDateTime.currentDateTime().addSecs(3600))
        stop_edit.setCalendarPopup(True)
        stop_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        folder_box = QComboBox()
        folder_box.addItem(tr("rec_folder_default"), "")
        for rel in self._rec_disk()[1]:
            folder_box.addItem(rel, rel)
        f.addRow(tr("playlist_name"), name_edit)
        f.addRow(tr("field_start"), start_edit)
        f.addRow(tr("field_stop"), stop_edit)
        if not on_server:
            f.addRow(tr("field_save_in"), folder_box)
        paired = getattr(self, "_hs_paired", lambda: None)() if on_server else None
        hint = QLabel(tr("hs_rec_schedule_hint", name=paired.name) if paired is not None
                      else tr("rec_schedule_hint", folder=self.rec.directory()))
        hint.setStyleSheet(f"color:{P['muted2']}; font-size:11px;")
        hint.setWordWrap(True)
        f.addRow(hint)
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        if d.exec() != QDialog.DialogCode.Accepted:
            return
        start_ts = start_edit.dateTime().toSecsSinceEpoch()
        stop_ts = stop_edit.dateTime().toSecsSinceEpoch()
        if stop_ts <= start_ts or stop_ts <= time.time():
            message_box.warning(
                self, tr("rec_schedule_recording").rstrip("."),
                tr("msg_stop_time_future"))
            return
        title = (name_edit.text().strip()
                 or self.channel_display_name(it))
        folder = folder_box.currentData()

        def here() -> None:
            if on_server and not (self._recorder_ready() and self._within_storage_cap()):
                return
            url, extra = self._scheduled_address(it)
            # Its channel, as a programme's recording keeps it: what plays is
            # recorded from the player when it is this channel (_rec_plays).
            extra.setdefault("stream_key", str(it["stream_id"]))
            self.rec.add_job(url, title, start_ts, stop_ts, folder,
                             icon=it.get("stream_icon"),
                             channel=self.channel_display_name(it),
                             extra=extra)
            hub_of(self).post(tr("rec_scheduled_for", title=title,
                                  when=format_when(start_ts)), ms=6000)
        if on_server:
            self._hs_schedule(it, title, start_ts, stop_ts, here)
        else:
            here()

    def _edit_job_times(self, job_id: str) -> None:
        job = next((j for j in self.rec.jobs if j["id"] == job_id), None)
        if not job or job["status"] != "scheduled" or rec_target.is_archive(job):
            return
        got = self._ask_job_times(job["title"], job["start"], job["stop"])
        if got is not None:
            self.rec.update_job_times(job_id, got[0], got[1])

    def _ask_job_times(self, title: str, start: float, stop) -> tuple[int, int] | None:
        """New times for a recording still to come - this computer's or the
        home server's (mw_rec_server): (start, stop), None for none."""
        d = QDialog(self)
        d.setWindowTitle(tr("msg_edit_time_title"))
        d.setMinimumWidth(380)
        f = QFormLayout(d)
        f.setSpacing(10)
        start_edit = QDateTimeEdit(
            QDateTime.fromSecsSinceEpoch(int(start)))
        start_edit.setCalendarPopup(True)
        start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        stop_edit = QDateTimeEdit(
            QDateTime.fromSecsSinceEpoch(int(stop or (start + 3600))))
        stop_edit.setCalendarPopup(True)
        stop_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        title_lbl = QLabel(title)
        title_lbl.setTextFormat(Qt.TextFormat.PlainText)    # the guide's title
        f.addRow(tr("field_title"), title_lbl)
        f.addRow(tr("field_start"), start_edit)
        f.addRow(tr("field_stop"), stop_edit)
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        was = [(e, e.dateTime(), int(at)) for e, at in
               ((start_edit, start), (stop_edit, stop or (start + 3600)))]
        if d.exec() != QDialog.DialogCode.Accepted:
            return None
        # A time left as it was is the same moment: in the hour that comes
        # twice as summer time ends the field alone means the first.
        start_ts, stop_ts = (at if e.dateTime() == shown else e.dateTime().toSecsSinceEpoch()
                             for e, shown, at in was)
        if stop_ts <= start_ts:
            message_box.warning(
                self, tr("msg_edit_time_title"),
                tr("msg_stop_after_start"))
            return None
        return start_ts, stop_ts

    def _selected_recordings(self, clicked_item=None) -> list[dict]:
        items = [self.list_model.item_at(ix.row())
                 for ix in self.listw.selectionModel().selectedRows()]
        items = [it for it in items if it and it.get("_path")
                 and it.get("_kind") == "recording"]
        if (not items and clicked_item
                and clicked_item.get("_path")
                and clicked_item.get("_kind") == "recording"):
            items = [clicked_item]
        return items

    def _remove_jobs_selected(self, clicked_item=None) -> None:
        items = [self.list_model.item_at(ix.row())
                 for ix in self.listw.selectionModel().selectedRows()]
        items = [it for it in items if it and it.get("_job")]
        if not items and clicked_item and clicked_item.get("_job"):
            items = [clicked_item]
        for it in items:
            if it.get("_status") == "recording":
                continue
            if it.get("_status") == "scheduled":
                self.rec.cancel(it["_job"])
            self.rec.remove_job(it["_job"])

    def _show_scheduled_manager(self) -> None:
        """A standalone panel listing the pending recordings (recording now +
        scheduled), soonest first, with Edit-times and Cancel right there - so
        upcoming recordings can be managed from the player or the EPG without
        hunting through the Recordings section's columns."""
        from PyQt6.QtWidgets import QWidget
        from . import rec_showings
        from .settings_ui import FlowLayout
        d = QDialog(self)
        d.setWindowTitle(tr("rec_scheduled_title"))
        d.setMinimumWidth(480)
        lay = QVBoxLayout(d)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)
        lst = QListWidget()
        lst.setAccessibleName(tr("rec_scheduled_title"))
        lst.setStyleSheet("QListWidget { font-size: 13px; }")
        lay.addWidget(lst)
        empty = QLabel(tr("rec_no_upcoming"))
        empty.setStyleSheet(f"color:{P['muted']}; font-size:13px;")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(empty)
        other = QPushButton(tr("rec_find_showing"))
        other.setAutoDefault(False)
        lay.addWidget(other)
        actions = QWidget()
        buttons = FlowLayout(actions)
        lay.addWidget(actions)
        rec_showings.controls(self, d, lay)
        row = QHBoxLayout()
        edit_btn = QPushButton(tr("rec_edit_times"))
        cancel_btn = QPushButton(tr("rec_cancel_scheduled"))
        cancel_btn.setStyleSheet(f"color:{P['rec']}; font-weight:600;")
        close_btn = QPushButton(tr("common_close"))
        # Which records when the account holds one of two (core/rec_priority.py).
        prio_lbl = QLabel(tr("rec_priority"))
        prio_box = priority_box(0)
        prio_lbl.setBuddy(prio_box)
        buttons.addWidget(edit_btn)
        buttons.addWidget(cancel_btn)
        row.addWidget(prio_lbl)
        row.addWidget(prio_box)
        row.addStretch(1)
        row.addWidget(close_btn)
        lay.addLayout(row)

        def selected_job():
            it = lst.currentItem()
            jid = it.data(Qt.ItemDataRole.UserRole) if it else None
            if jid is None:
                return None
            return next((j for j in self.rec.jobs if j["id"] == jid), None)

        def refresh():
            keep = selected_job()
            lst.clear()
            pending = sorted(
                (j for j in self.rec.jobs
                 if j["status"] in ("recording", "scheduled")),
                key=lambda j: j.get("start") or 0)
            clashes = rec_showings.conflicts_here(self, pending)
            for j in pending:
                item = self._job_item(j)
                name = item["name"]
                if j.get("auto_target") and rec_showings.allowed(self):
                    playlist = self.playlist_store.get(j.get("source")) or {}
                    if playlist.get("name"):
                        name += " · " + str(playlist["name"])
                if j["id"] in clashes:
                    name = tr("rec_conflict") + " · " + name
                level = rec_priority.of(j)
                if level != rec_priority.NORMAL:
                    name += f"  —  {tr('rec_priority')}: {priority_words(level)}"
                li = QListWidgetItem(name)
                li.setData(Qt.ItemDataRole.UserRole, j["id"])
                lst.addItem(li)
            has = bool(pending)
            lst.setVisible(has)
            actions.setVisible(has)
            prio_lbl.setVisible(has)
            prio_box.setVisible(has)
            empty.setVisible(not has)
            if has:
                ids = [j["id"] for j in pending]
                lst.setCurrentRow(ids.index(keep["id"]) if keep and keep["id"] in ids else 0)
            _sync_buttons()

        def _sync_buttons():
            job = selected_job()
            # Times are only editable before it starts; cancel works for both a
            # scheduled job and one recording right now.
            edit_btn.setEnabled(bool(job) and job["status"] == "scheduled" and not rec_target.is_archive(job))
            cancel_btn.setEnabled(bool(job))
            other.setVisible(rec_showings.available(self, job))
            # A priority is the scheduler's: set before a recording starts,
            # and only for what this window holds itself.
            prio_box.blockSignals(True)
            prio_box.setCurrentIndex(max(0, prio_box.findData(rec_priority.of(job or {}))))
            prio_box.blockSignals(False)
            prio_box.setEnabled(bool(job) and job["status"] == "scheduled"
                                and not job.get("_elsewhere"))

        def do_priority(_index: int) -> None:
            job = selected_job()
            if job and job["status"] == "scheduled":
                self.rec.set_priority(job["id"], int(prio_box.currentData()))

        def do_edit():
            job = selected_job()
            if job and job["status"] == "scheduled":
                self._edit_job_times(job["id"])

        def do_cancel():
            job = selected_job()
            if not job:
                return
            if confirm(d, tr("rec_scheduled_title"),
                       tr("rec_cancel_scheduled") + f"\n\n{job['title']}",
                       default_yes=False, danger=True):
                self.rec.cancel(job["id"])

        lst.currentItemChanged.connect(lambda *_: _sync_buttons())
        lst.itemDoubleClicked.connect(lambda *_: do_edit())
        edit_btn.clicked.connect(do_edit)
        other.clicked.connect(lambda: rec_showings.show(self, d, selected_job()))
        cancel_btn.clicked.connect(do_cancel)
        prio_box.currentIndexChanged.connect(do_priority)
        close_btn.clicked.connect(d.accept)
        # Keep the panel live as jobs start / finish / get cancelled while open.
        self.rec.jobs_changed.connect(refresh)
        d.finished.connect(
            lambda *_: self.rec.jobs_changed.disconnect(refresh))
        refresh()
        d.exec()

    def _rec_not_recorded(self, items: list[dict]) -> list[dict]:
        """*items* without those being recorded now, which are neither
        deleted, renamed nor moved (core/recording.job_writing). With one
        of them alone, stopping it is asked instead."""
        left = [it for it in items if self.rec.job_writing(it["_path"]) is None]
        if len(items) == 1 and not left:
            self._rec_ask_stop((self.rec.job_writing(items[0]["_path"]) or {}).get("id"))
        elif len(left) < len(items):
            log.info("record: %d recording(s) being recorded now left as they are",
                     len(items) - len(left))
        return left

    def _delete_recordings_selected(self, clicked_item=None) -> None:
        # The cards just picked on the Recordings place are the list's now.
        mirror = getattr(self, "_rp_mirror", None)
        if mirror is not None and self._place_rec_active():
            mirror.settle()
        cur = self.cat_list.currentItem()
        if self._rec_server_shown():
            # The home server's library: a recording deleted there, with
            # admin alone, asked first (mw_home_server); a job to come
            # cancelled, one done taken off its list, one that records left
            # recording, as here - one at a time (mw_rec_server).
            ix = self.listw.currentIndex()
            it = clicked_item or (self.list_model.item_at(ix.row()) if ix.isValid() else None)
            if it and it.get("_srv"):
                self._hs_rec_delete(it)
            elif it and isinstance(it.get("_srvjob"), dict) \
                    and it["_srvjob"].get("status") != "recording":
                self._rec_srv_cancel(it)
            return
        # Upcoming lists recordings to come as Active & scheduled does: the
        # Delete key cancels and removes them there too (it did nothing).
        if cur and cur.data(Qt.ItemDataRole.UserRole) in ("__jobs__", "__upcoming__"):
            self._remove_jobs_selected(clicked_item)
            return
        items = self._rec_not_recorded(self._selected_recordings(clicked_item))
        if not items:
            return
        what = (tr("rec_n_recordings", n=len(items)) if len(items) > 1
                else f"'{items[0]['name']}'")
        if not confirm(self, tr("msg_delete_rec_title"),
                       tr("msg_delete_rec_body", what=what), danger=True):
            return
        for it in items:
            try:
                self.rec.delete_recording(it["_path"])
                self._rec_watched().unmark(it["_path"])
            except OSError as e:
                self._set_status(tr("rec_delete_failed", error=e),
                                 error=True)
        cur = self.cat_list.currentItem()
        self._load_items(
            cur.data(Qt.ItemDataRole.UserRole) if cur else None)

    def _delete_all_recordings(self) -> None:
        """Delete every recording in the folder currently shown (all of them
        when 'All recordings' is selected). A single confirm, so a user with a
        cluttered Recordings section can clear it out without ticking each row."""
        cur = self.cat_list.currentItem()
        sel = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        folder = "" if (sel in (None, "__all__", "__jobs__")) else sel
        items = self._rec_not_recorded(
            [it for it in self._rec_disk(None if folder == "" else folder)[0]
             if it.get("_path")])
        if not items:
            return
        if not confirm(self, tr("msg_delete_rec_title"),
                       tr("msg_delete_rec_body",
                          what=tr("rec_n_recordings", n=len(items))), danger=True):
            return
        for it in items:
            try:
                self.rec.delete_recording(it["_path"])
                self._rec_watched().unmark(it["_path"])
            except OSError as e:
                self._set_status(tr("rec_delete_failed", error=e),
                                 error=True)
        self._load_items(sel)

    def _rename_recording(self, it) -> None:
        path = it.get("_path")
        if not path or not self._rec_not_recorded([it]):
            return
        name, ok = message_box.get_text(
            self, tr("msg_rename_rec_title"), tr("cm_new_name"),
            text=it.get("name", ""))
        name = (safe_filename(name.strip())
                if ok and name.strip() else "")
        if not name:
            return
        new_path = free_path(os.path.join(
            os.path.dirname(path),
            name + os.path.splitext(path)[1]), current=path)
        self.rec.hide_now([path])
        try:
            self.rec.info_ahead(path, new_path)
            os.rename(path, new_path)
            self.rec.move_info(path, new_path)   # keep the info sidecar attached
            self._rec_file_moved(path, new_path)
        except OSError as e:
            self.rec.info_back(path, new_path)
            message_box.warning(self, tr("msg_rename_rec_title"), str(e))
        cur = self.cat_list.currentItem()
        self._load_items(
            cur.data(Qt.ItemDataRole.UserRole) if cur else None)

    def _edit_recording_info(self, it) -> None:
        """Let the user set a display title and description for a recording,
        stored in a sidecar next to the file (the filename stays untouched)."""
        path = it.get("_path")
        if not path:
            return
        info = self.rec.read_info(path)
        d = QDialog(self)
        d.setWindowTitle(tr("rec_info_title"))
        d.setMinimumWidth(420)
        lay = QVBoxLayout(d)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(8)
        lay.addWidget(QLabel(tr("rec_info_name")))
        title_edit = QLineEdit(info.get("title") or it.get("_filename", ""))
        title_edit.setAccessibleName(tr("rec_info_name"))
        lay.addWidget(title_edit)
        lay.addWidget(QLabel(tr("rec_info_desc")))
        from PyQt6.QtWidgets import QPlainTextEdit
        desc_edit = QPlainTextEdit(info.get("description", ""))
        desc_edit.setAccessibleName(tr("rec_info_desc"))
        desc_edit.setTabChangesFocus(True)
        desc_edit.setMinimumHeight(120)
        lay.addWidget(desc_edit)
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(d.accept)
        btns.rejected.connect(d.reject)
        lay.addWidget(btns)
        if d.exec() != QDialog.DialogCode.Accepted:
            return
        if not self.rec.write_info(path, title_edit.text(),
                                   desc_edit.toPlainText()):
            message_box.warning(self, tr("rec_info_title"), tr("rec_hide_failed"))
        cur = self.cat_list.currentItem()
        self._load_items(
            cur.data(Qt.ItemDataRole.UserRole) if cur else None)

    def _move_recordings(self, items: list[dict],
                         folder: str) -> None:
        items = self._rec_not_recorded(items)
        if not items:
            return
        target = os.path.join(self.rec.directory(), folder)
        self.rec.hide_now([it["_path"] for it in items])
        try:
            os.makedirs(target, exist_ok=True)
            for it in items:
                dest = free_path(
                    os.path.join(target, os.path.basename(it["_path"])),
                    current=it["_path"])
                try:
                    self.rec.info_ahead(it["_path"], dest)
                    shutil.move(it["_path"], dest)
                except OSError:
                    self.rec.info_back(it["_path"], dest)
                    raise
                self.rec.move_info(it["_path"], dest)
                self._rec_file_moved(it["_path"], dest)
        except OSError as e:
            message_box.warning(self, tr("msg_move_rec_title"), str(e))
        self._load_categories()

    def _new_rec_folder(self, items=None) -> None:
        name, ok = message_box.get_text(
            self, tr("msg_new_folder_title"), tr("msg_folder_name"))
        name = (safe_filename(name.strip())
                if ok and name.strip() else "")
        if not name:
            return
        try:
            os.makedirs(
                os.path.join(self.rec.directory(), name),
                exist_ok=True)
        except OSError as e:
            message_box.warning(self, tr("msg_new_folder_title"), str(e))
            return
        if items:
            self._move_recordings(items, name)
        else:
            self._load_categories()

    # -- recording context menu ----------------------------------------------------

    def _rec_context_menu(self, pos, it, at=None) -> None:
        """A recording's menu, or a recording to come's - at the list's
        *pos*, or at the screen's point *at* (a card of the Recordings
        place)."""
        if it.get("_srv") or isinstance(it.get("_srvjob"), dict):
            from PyQt6.QtGui import QCursor
            where = at if at is not None else QCursor.pos()
            if it.get("_srv"):
                self._hs_rec_menu(it, where)
            else:
                self._rec_srv_job_menu(it, where)   # the home server's (mw_rec_server)
            return
        m = QMenu(self)
        if it.get("_kind") == "recjob":
            status = it.get("_status")
            if it.get("_path"):
                m.addAction(tr("common_watch"), lambda: self.play_item(it))
            if status == "recording":
                m.addAction(tr("rec_stop_recording"),
                            lambda: self.rec.cancel(it["_job"]))
            elif status == "scheduled":
                if it.get("_held"):
                    m.addAction(tr("rec_record_anyway"),
                                partial(self._rec_go_ahead, it["_job"]))
                if not it.get("_archive"):
                    m.addAction(tr("rec_edit_times"),
                                lambda: self._edit_job_times(it["_job"]))
                from . import rec_showings
                job = next((j for j in self.rec.jobs if j["id"] == it["_job"]), None)
                if rec_showings.available(self, job):
                    m.addAction(tr("rec_find_showing"), lambda: rec_showings.show(self, self, job))
                m.addAction(tr("rec_cancel_scheduled"),
                            lambda: self.rec.cancel(it["_job"]))
            else:
                m.addAction(tr("rec_remove_from_list"),
                            lambda: self._remove_jobs_selected(it))
            m.addSeparator()
            m.addAction(tr("rec_clear_finished"),
                        lambda: self.rec.clear_finished())
        else:
            items = self._selected_recordings(it)
            many = len(items) > 1
            m.addAction(tr("btn_play"),
                        lambda: self.play_item(it))
            m.addAction(tr("own_window_open"),
                        lambda: self.play_item(it, external=True))
            self._virtual_menu(m, it, recordings=True)
            m.addSeparator()
            # Watched, as its card says (core/rec_view.WatchedMarks).
            m.addAction(tr("rec_mark_unwatched") if self._rec_watched().has(it.get("_path") or "")
                        else tr("rec_mark_watched"),
                        partial(self._rec_toggle_watched, it))
            # Keep: a series rule's retention never deletes it
            # (core/rec_retention.py).
            keep = m.addAction(tr("rec_keep"))
            keep.setCheckable(True)
            keep.setChecked(bool(it.get("_keep")))
            keep.toggled.connect(partial(self._rec_set_keep, items))
            # Hidden from the home server's devices: where there is a server
            # here, or one hidden already.
            if it.get("_hidden") or self._rec_srv_api() is not None:
                hide = m.addAction(tr("rec_hide"))
                hide.setCheckable(True)
                hide.setChecked(bool(it.get("_hidden")))
                hide.toggled.connect(partial(self._rec_set_hidden, items))
            m.addAction(tr("btn_open_folder"),
                        partial(self._rec_open_folder_of, it))
            # Subtitles made from the recording's own sound (mw_whisper).
            if not many:
                path = str(it.get("_path") or "")
                self._whisper_menu(m, path, "recording", self._item_key(it) or path,
                                   str(it.get("name") or ""))
            m.addSeparator()
            m.addAction(tr("ctx_rename"),
                        lambda: self._rename_recording(it))
            m.addAction(tr("rec_edit_info"),
                        lambda: self._edit_recording_info(it))
            move = submenu(m, tr("ctx_move_to") if not many
                else tr("rec_move_n", n=len(items)))
            move.addAction(
                tr("rec_move_root"),
                lambda: self._move_recordings(items, ""))
            for rel in self._rec_disk()[1]:
                move.addAction(
                    rel,
                    lambda rel=rel: self._move_recordings(items, rel))
            move.addSeparator()
            move.addAction(tr("ctx_new_folder"),
                           lambda: self._new_rec_folder(items))
            m.addAction(
                tr("ctx_delete") if not many
                else tr("rec_delete_n", n=len(items)),
                lambda: self._delete_recordings_selected(it))
            m.addAction(tr("rec_delete_all"),
                        lambda: self._delete_all_recordings())
        m.addSeparator()
        m.addAction(tr("ctx_new_folder"), lambda: self._new_rec_folder())
        m.addAction(tr("rec_change_folder"),
                    lambda: self._choose_rec_dir())
        m.exec(at if at is not None else self.listw.viewport().mapToGlobal(pos))

    def _rec_set_keep(self, items: list[dict], on: bool) -> None:
        """Keep, or not, on the recordings picked: a series rule's retention
        never deletes one kept (its sidecar's ``keep``)."""
        failed = False
        for it in items:
            path = str(it.get("_path") or "")
            if path and self.rec.set_keep(path, on):
                it["_keep"] = bool(on)
            else:
                failed = True
        if failed:
            message_box.warning(self, tr("rec_info_title"), tr("rec_hide_failed"))
        cur = self.cat_list.currentItem()
        if self.mode == "rec":
            self._load_items(cur.data(Qt.ItemDataRole.UserRole) if cur else None)

    def _rec_srv_api(self) -> Any:
        """This window's own running home server's API, or None."""
        from .set_home_devices import api_of
        return api_of(self)

    def _rec_set_hidden(self, items: list[dict], on: bool) -> None:
        """The recordings picked hidden from the home server's devices - every
        one but an admin's - or shown to them again (their sidecar's
        ``hidden``): out of its server's lists at once, written off this
        thread (core/rec_hide.py), told when it is done (_rec_hides_done)."""
        found = [it for it in items if it.get("_path")]
        for it in found:
            it["_hidden"] = bool(on)            # what the next press turns
        paths = [str(it["_path"]) for it in found]
        self.rec.hide_later(paths, bool(on))
        api = self._rec_srv_api()
        if api is not None:
            from ..services.server_rec import hidden_changed
            hidden_changed(api, paths, bool(on))

    def _rec_hides_done(self, failed: list) -> None:
        """The recordings picked are written, but for *failed*: this
        window's home server reads its folders again, the list shown again."""
        api = self._rec_srv_api()
        if api is not None:
            from ..services.server_rec import hidden_changed
            hidden_changed(api, [], False)
        self.rec.hides_told()
        if failed:
            message_box.warning(self, tr("rec_hide"), tr("rec_hide_failed"))
        cur = self.cat_list.currentItem()
        if self.mode == "rec":
            self._load_items(cur.data(Qt.ItemDataRole.UserRole) if cur else None)

    def _rec_playing_files(self) -> list[str]:
        """(RecordingManager.playing) The files of this computer that play
        now - the docked player's, each multiview cell's, a cast's: a
        series rule's retention leaves them alone (core/rec_retention.py).
        Raises when the player cannot say: nothing is deleted then."""
        found: list[object] = []
        p = getattr(self, "player", None)
        if p is not None:
            found.append(getattr(p, "current_url", None))
        win = getattr(self, "_multiview_win", None)
        found.extend(getattr(c, "url", None) for c in (getattr(win, "cells", None) or []))
        ctx = getattr(self, "_cast_ctx", None) or {}
        cast = getattr(self, "cast", None)
        if ctx and getattr(cast, "active", None) is not None:
            found.extend((ctx.get("row_url"), ctx.get("row_source")))
        out = []
        for url in found:
            if not isinstance(url, str) or not url:
                continue
            if url.lower().startswith("file:"):
                from ..core.commands import file_url_path
                url = file_url_path(url) or ""
            if url and not connections.is_network(url) and os.path.isabs(url):
                out.append(url)
        return out

    def _rec_file_moved(self, old: str, new: str) -> None:
        """A recording has another path - renamed, moved or saved as MP4:
        its job, its watched mark and where it got to go with it."""
        self.rec.moved(old, new)
        self._rec_watched().moved(old, new)
        self.resume.moved(old, new)

    def _rec_files_removed(self, paths: list) -> None:
        """A series rule's retention deleted *paths* (core/recording.py):
        the marks read again - it took them off every profile's - and the
        list shown again."""
        marks = getattr(self, "_rp_marks", None)
        if marks is not None:
            marks.reload()
        if getattr(self, "mode", None) == "rec":
            cur = self.cat_list.currentItem()
            self._load_items(cur.data(Qt.ItemDataRole.UserRole) if cur else None)

    def _rec_open_folder_of(self, it) -> None:
        """The folder a recording is in, in the system's file manager."""
        from ..core.xdg import open_folder
        folder = os.path.dirname(str(it.get("_path") or "")) or self.rec.directory()
        if os.path.isdir(folder):
            open_folder(folder)
