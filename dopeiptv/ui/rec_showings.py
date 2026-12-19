"""Find another showing in the active source's cached guide. Opened on demand."""
from __future__ import annotations

import time

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout

from ..core import privacy, rec_conflicts as conflicts, series_rules as sr
from ..core.optional_tools import enabled
from ..core.workers import run_async
from ..i18n import tr
from .qt_i18n import format_when


def _allowed(win) -> bool:
    return (enabled(win.settings, "recording")
            and not privacy.withheld() and not privacy.keeping_nothing()
            and not win._profile_kids() and not win._profile_locked()
            and "live" not in win._load_off())


def available(win, job: dict | None) -> bool:
    if not job or not _allowed(win):
        return False
    active = win._rec_source()
    if job.get("source_kind") and job["source_kind"] != active.get("source_kind"):
        return False
    return bool(conflicts.movable(job, active.get("source", ""), time.time())
                and win.xmltv is not None and win.xmltv.is_loaded()
                and callable(getattr(win.client, "held_live", None)))


def capacity(win, source: str) -> tuple[dict, int]:
    accounts = win._conn_accounts()
    cap = win._conn_cap(accounts.get(source, source)) or 1
    if cap > 1 and not win._rec_more(source):
        cap = 1
    # The cache only. Never wake a box for the sake of showing a suggestion.
    state = win._tuner_cache().state(source)
    if state is not None and state.tuners:
        cap = min(cap, state.tuners)
    return accounts, max(1, cap)


def conflicts_here(win, jobs: list[dict]) -> set[str]:
    """Mark the actual overlapping recording windows in the manager."""
    if not _allowed(win):
        return set()
    source = win._rec_source().get("source", "")
    if not source:
        return set()
    accounts, cap = capacity(win, source)
    return conflicts.clashes(jobs, source, accounts, cap)


def _search(client, guide, job, keep, shift, rule, taken):
    return conflicts.find(job, client.held_live(), guide.programmes_in,
                          keep, time.time(), shift, rule, taken)


def show(win, parent, job: dict | None) -> None:
    if job is None or not available(win, job):
        return
    client, guide, rec = win.client, win.xmltv, win.rec
    source = job["source"]
    shift = win._epg_delay_minutes() * 60
    profile = win._profile_gen
    store = win.series_rules
    rule = store.get(job["rule"]) if job.get("rule") else None
    original = dict(job)
    dlg = QDialog(parent)
    dlg.setWindowTitle(tr("rec_showings"))
    dlg.resize(540, 340)
    layout = QVBoxLayout(dlg)
    heading = QLabel()
    heading.setTextFormat(Qt.TextFormat.PlainText)
    heading.setText(f"{job['title']} · {job.get('channel') or ''}\n"
                    f"{format_when(job['start'])} – {format_when(job['stop'])}")
    heading.setWordWrap(True)
    layout.addWidget(heading)
    note = QLabel()
    note.setWordWrap(True)
    note.setTextFormat(Qt.TextFormat.PlainText)
    layout.addWidget(note)
    choices = QListWidget()
    choices.setAccessibleName(tr("rec_showings"))
    layout.addWidget(choices)
    row = QHBoxLayout()
    row.addStretch()
    move = QPushButton(tr("rec_showings_move"))
    move.setAutoDefault(False)
    close = QPushButton(tr("common_close"))
    close.setDefault(True)
    close.clicked.connect(dlg.reject)
    row.addWidget(move)
    row.addWidget(close)
    layout.addLayout(row)
    shown: list[conflicts.Showing] = []

    def current() -> bool:
        return (not sip.isdeleted(dlg) and dlg.isVisible()
                and win.client is client and win.xmltv is guide and win.rec is rec
                and win._profile_gen == profile and win.series_rules is store
                and win._epg_delay_minutes() * 60 == shift and available(win, job)
                and any(j is job for j in rec.jobs) and job == original
                and (not job.get("rule") or rule == store.get(job["rule"])))

    def check() -> bool:
        if current():
            return True
        if not sip.isdeleted(dlg):
            dlg.reject()
        return False

    def scan(selected: conflicts.Showing | None = None) -> None:
        if not check():
            return
        note.setText(tr("common_loading"))
        move.setEnabled(False)
        choices.setEnabled(False)

        def done(results):
            if not check():
                return
            rec.refresh_shared()
            if not check():
                return
            accounts, limit = capacity(win, source)
            keep = win._catalog_filter("live")
            free = [x for x in results if x.start > time.time() + sr.LEAD_S and keep(x.channel)
                    and not conflicts.duplicate(rec.jobs, job, x)
                    and conflicts.room(rec.jobs, job, accounts, limit, x.start, x.stop)]
            if selected is not None:
                # The actual click: both slots were matched again, against
                # current guide entries, channel visibility and capacity.
                item = selected.channel
                name = win._series_channel_name(item)
                if selected not in free or not rec.move_showing(
                        job, source=source, stream_id=item["stream_id"], channel=name,
                        icon=item.get("stream_icon") or "", start=selected.start, stop=selected.stop,
                        prog_start=selected.prog_start, prog_stop=selected.prog_stop):
                    note.setText(tr("rec_showings_changed"))
                    choices.clear()
                    return
                if rule:
                    airing = sr.Airing(rule["id"], item, sr.stream_key(item), job["title"],
                                       selected.prog_start, selected.prog_stop, source=source)
                    store.remember([sr.Plan(airing, selected.start, selected.stop)])
                win._flash_status(tr("rec_scheduled_for", title=job["title"], when=format_when(selected.start)))
                dlg.accept()
                return
            shown.extend(free[:conflicts.MOST])
            hint = tr("rec_showings_hint") if shown else tr("rec_showings_none")
            if not conflicts.room(rec.jobs, job, accounts, limit, job["start"], job["stop"]):
                hint = tr("rec_conflict_note") + "\n" + hint
            note.setText(hint)
            for x in shown:
                text = f"{format_when(x.start)} – {format_when(x.stop)} · {win._series_channel_name(x.channel)}"
                if x.repeat:
                    text += " · " + tr("rec_showings_repeat")
                choices.addItem(text)
            if shown:
                choices.setEnabled(True)
                choices.setCurrentRow(0)
                choices.setFocus()
                move.setEnabled(True)

        run_async(win.pool, _search, done, lambda _e: done([]), client, guide, original,
                  win._catalog_filter("live"), shift, rule, store.taken() if rule else [])

    move.clicked.connect(lambda: scan(shown[choices.currentRow()]) if choices.currentRow() >= 0 else None)
    # A profile can change via a remote even while this dialog is open.
    watch = QTimer(dlg)
    watch.timeout.connect(check)
    watch.start(500)
    QTimer.singleShot(0, scan)
    dlg.exec()
    watch.stop()
    dlg.deleteLater()
