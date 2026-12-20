"""Desktop recording manager: change one booking or opt in to conflict resolution."""
from __future__ import annotations

import time
from functools import partial

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QGroupBox, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout,
)

from ..core import rec_conflicts as conflicts, rec_priority, series_rules as sr
from ..core.workers import run_async
from ..i18n import tr
from .qt_i18n import format_when
from .rec_alternatives import (
    OPTIONS, Option, Request, Search, allowed, capacity, choices as opted,
    pending, stamp,
)


def available(win, job: dict | None) -> bool:
    if not job or not allowed(win):
        return False
    active = win._rec_source()
    if job.get("source_kind") and job["source_kind"] != active.get("source_kind"):
        return False
    return bool(conflicts.movable(job, active.get("source", ""), time.time())
                and win.xmltv is not None and win.xmltv.is_loaded()
                and callable(getattr(win.client, "held_live", None)))


def conflicts_here(win, jobs: list[dict]) -> set[str]:
    """Mark the actual overlapping recording windows in the manager."""
    if not allowed(win):
        return set()
    source = win._rec_source().get("source", "")
    if not source:
        return set()
    accounts, cap = capacity(win, source)
    return conflicts.clashes(jobs, source, accounts, cap)


def show(win, parent, job: dict | None) -> None:
    if job is None or not available(win, job):
        return
    rec = win.rec
    source = job["source"]
    store = win.series_rules
    rule = store.get(job["rule"]) if job.get("rule") else None
    req = Request(job, rule)
    search = Search(win, [req], automatic=False)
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
    shown: list[Option] = []

    def current() -> bool:
        return (not sip.isdeleted(dlg) and dlg.isVisible()
                and search.current(win) and available(win, job) and search.valid(win, req))

    def check() -> bool:
        if current():
            return True
        if not sip.isdeleted(dlg):
            dlg.reject()
        return False

    def scan(selected: Option | None = None) -> None:
        if not check():
            return
        note.setText(tr("common_loading"))
        move.setEnabled(False)
        choices.setEnabled(False)

        def done(results):
            if not check():
                return
            if selected is not None:
                if not results or not search.commit(win, req, results[0], selected):
                    note.setText(tr("rec_showings_changed"))
                    choices.clear()
                    return
                dlg.accept()
                return
            rec.refresh_shared()
            if not check():
                return
            accounts, limit = capacity(win, source)
            shown.extend(search.free(win, req, results[0]) if results else [])
            hint = tr("rec_showings_hint") if shown else tr("rec_showings_none")
            if not conflicts.room(rec.jobs, job, accounts, limit, job["start"], job["stop"]):
                hint = tr("rec_conflict_note") + "\n" + hint
            note.setText(hint)
            for x in shown:
                text = f"{format_when(x.start)} – {format_when(x.stop)} · {x.label}"
                if x.airing and x.airing.repeat:
                    text += " · " + tr("rec_showings_repeat")
                choices.addItem(text)
            if shown:
                choices.setEnabled(True)
                choices.setCurrentRow(0)
                choices.setFocus()
                move.setEnabled(True)

        run_async(win.pool, search.run, done, lambda _e: done([]))

    move.clicked.connect(lambda: scan(shown[choices.currentRow()]) if choices.currentRow() >= 0 else None)
    # A profile can change via a remote even while this dialog is open.
    watch = QTimer(dlg)
    watch.timeout.connect(check)
    watch.start(500)
    QTimer.singleShot(0, scan)
    dlg.exec()
    watch.stop()
    dlg.deleteLater()


def controls(win, dialog, layout) -> None:
    """Three independent consents, all off on a fresh profile."""
    if not allowed(win):
        return
    active = win._rec_source().get("source", "")
    if not stamp(win, active) and not opted(win):
        return
    profile = win._profile_gen
    group = QGroupBox(tr("rec_auto_title"))
    box = QVBoxLayout(group)
    note = QLabel(tr("rec_auto_hint"))
    note.setWordWrap(True)
    box.addWidget(note)

    def valid() -> bool:
        return (profile == win._profile_gen and allowed(win)
                and win._rec_source().get("source") == active)

    def save(key: str, on: bool) -> None:
        if not valid() or on and not stamp(win, active):
            dialog.reject()
            return
        win.settings.setValue(key, "true" if on else "false")
        if on:
            request(win)

    for key in OPTIONS:
        check = QCheckBox(tr(key))
        check.setChecked(key in opted(win))
        check.setEnabled(check.isChecked() or bool(stamp(win, active)))
        check.setAccessibleDescription(note.text())
        check.toggled.connect(partial(save, key))
        box.addWidget(check)
    layout.addWidget(group)
    timer = QTimer(dialog)
    timer.timeout.connect(lambda: None if valid() else dialog.reject())
    dialog.finished.connect(lambda _r: timer.stop())
    timer.start(500)


def automatic(win) -> bool:
    if not opted(win) or not allowed(win) or getattr(win.rec, "_shut", False):
        return False
    source = win._rec_source()
    return bool(source.get("source_kind") == "xtream" and stamp(win, source.get("source", ""))
                and getattr(win, "xmltv", None) is not None and win.xmltv.is_loaded()
                and callable(getattr(win.client, "held_live", None)))


def request(win, missed=()) -> None:
    """Coalesce guide and job events. One worker at a time for the window."""
    if not automatic(win):
        return
    if missed:
        win._rec_missed = (win._profile_gen, win.client, win.series_rules, tuple(missed))
    if getattr(win, "_rec_scan_busy", False):
        win._rec_scan_again = True
        return
    win._rec_scan_busy = True
    QTimer.singleShot(200, partial(_resolve, win, win._profile_gen, win.client))


def _resolve(win, profile, client) -> None:
    def finish() -> None:
        win._rec_scan_busy = False
        if getattr(win, "_rec_scan_again", False):
            win._rec_scan_again = False
            request(win)

    missed = getattr(win, "_rec_missed", None)
    win._rec_missed = None
    if profile != win._profile_gen or client is not win.client or not automatic(win):
        finish()
        return
    win.rec.refresh_shared()
    source = win._rec_source()["source"]
    store = win.series_rules
    accounts, limit = capacity(win, source)
    clashes = conflicts.clashes(win.rec.jobs, source, accounts, limit)
    requests = []
    now = time.time()
    for job in win.rec.jobs:
        if (job.get("id") not in clashes or job.get("auto_target")
                or job.get("source_kind") != "xtream"
                or not conflicts.movable(job, source, now + sr.LEAD_S)
                or not conflicts.displaced(win.rec.jobs, job, accounts, limit)):
            continue
        rule = store.get(job["rule"]) if job.get("rule") else None
        requests.append(Request(job, rule))
    if missed and missed[:3] == (win._profile_gen, win.client, store):
        for airing, why in missed[3]:
            if why == sr.CONNECTIONS:
                req = pending(win, airing)
                if req and conflicts.movable(req.job, source, now + sr.LEAD_S):
                    requests.append(req)
    if not requests:
        finish()
        return
    requests.sort(key=lambda r: (-rec_priority.of(r.job), r.job["start"]))
    search = Search(win, requests[:conflicts.MOST], automatic=True)

    def found(results) -> None:
        try:
            if not search.current(win):
                return
            for req, result in zip(search.requests, results, strict=True):
                if result.airings or result.archive:
                    search.commit(win, req, result)
        finally:
            finish()

    run_async(win.pool, search.run, found, lambda _e: finish())
