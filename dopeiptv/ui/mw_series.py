"""Series recordings in the window: "Record series…" on a programme, the
rules looked through the guide when it loads and with the guide's own
20-minute check, and what they find scheduled with the recorder - or, for a
rule that reminds ("Remind me" in the same dialog), set as reminders, which
fire as every reminder does (mw_reminders).

The matching, the padding and the no-duplicates rules are core/series_rules.py,
the look through the guide and the scheduling core/series_plan.py - which
``dopeiptv --server`` runs too while no window does (services/server_recorder.py):
this is the glue: the dialog, the work on the pool, the reminders, and the
jobs added on the window's thread.

An Enigma2 box with the AutoTimer plugin records series by itself, even
while the computer is off: "Record series…" offers a rule on the box
(ui/autotimer_ui.py's editor), and the look through the guide asks the box
what it will record (its timers and a simulate, on the pool) - an airing
the box records is left to it and said so, and a recording a rule
scheduled before the box took it on is taken off the list.
"""

from __future__ import annotations

import time

from functools import partial

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QRadioButton,
)

from ..core import rec_priority, rec_retention, series_plan, series_rules
from ..core.log import log
from ..core.optional_tools import enabled
from ..core.recording import episodes_on_disk
from ..core.privacy import for_log
from ..core.workers import run_async
from ..i18n import tr
from .theme import P


# What is shared with the server's recorder (services/server_recorder.py),
# by the names they always had here.
Airings = series_plan.Airings
_box_records = series_plan.box_records
_find = series_plan.find
links_later = series_plan.links_later


def keep_words(limit: tuple[str, int]) -> str:
    """How many recordings a rule keeps (core/rec_retention.py), in words."""
    kind, n = limit
    return tr("series_keep_latest", n=n) if kind == rec_retention.LATEST else tr("stats_days", n=n)


def _another_choice(form, rule: dict | None = None) -> QCheckBox:
    check = QCheckBox(tr("series_try_another"))
    check.setToolTip(tr("series_try_another_hint"))
    check.setAccessibleDescription(tr("series_try_another_hint"))
    check.setChecked(series_rules.try_another(rule))
    form.addRow("", check)
    return check


class _RuleOptions:
    """The rule editor's rows of what a recording rule does with what it
    records: shown or hidden together (a reminder records nothing)."""

    def __init__(self, rows: list, priority, keep) -> None:
        self.rows = rows
        self.priority = priority
        self.keep = keep

    def limit(self) -> tuple[str, int] | None:
        """How many recordings the editor says to keep (None: every one)."""
        kind, _, n = str(self.keep.currentData() or "").partition(":")
        return rec_retention.limit_of({rec_retention.KEY: {kind: int(n)}}) if n.isdigit() else None

    def shown(self, on: bool) -> None:
        for lbl, field in self.rows:
            lbl.setVisible(on)
            field.setVisible(on)


class _SeriesMixin:
    """MainWindow mixin: series recording rules."""

    def _record_series(self, ch: dict | None, title: str = "",
                       word: bool = False, parent=None,
                       remind: bool = False) -> dict | None:
        """Ask how to record a series - the exact title or a word in it, on
        *ch* only or on any channel, each airing recorded or (*remind*, the
        dialog's other choice) reminded of - keep the rule and schedule what
        the guide has of it. The rule, or None when nothing was added."""
        d = QDialog(parent or self)
        d.setMinimumWidth(420)
        f = QFormLayout(d)
        f.setSpacing(10)
        text = QLineEdit(" ".join((title or "").split()))
        kind = QComboBox()
        kind.addItem(tr("series_match_title"), series_rules.EXACT)
        kind.addItem(tr("series_match_word"), series_rules.WORD)
        kind.setCurrentIndex(1 if word else 0)
        where = QComboBox()
        if ch is not None and series_rules.stream_key(ch):
            where.addItem(tr("series_where_this",
                             channel=self._series_channel_name(ch)),
                          series_rules.THIS)
        where.addItem(tr("series_where_any"), series_rules.ANY)
        # Record, or remind: the same rule, another thing done with each
        # airing it finds.
        record_btn = QRadioButton(tr("series_do_record"))
        remind_btn = QRadioButton(tr("series_do_remind"))
        # A box with AutoTimer can take the rule itself (unless it is known
        # to have none).
        box_btn = QRadioButton(tr("at_do_box"))
        group = QButtonGroup(d)
        group.addButton(record_btn)
        group.addButton(remind_btn)
        group.addButton(box_btn)
        (remind_btn if remind else record_btn).setChecked(True)
        choice = QHBoxLayout()
        choice.setSpacing(16)
        choice.addWidget(record_btn)
        choice.addWidget(remind_btn)
        choice.addWidget(box_btn)
        box_btn.setVisible(self._autotimer_offered())
        choice.addStretch(1)
        f.addRow(tr("series_do"), choice)
        f.addRow(tr("series_text"), text)
        f.addRow(tr("series_match"), kind)
        f.addRow(tr("series_where"), where)
        # Only what the guide does not say was shown before, and an episode
        # the rule has not had (core/series_rules.only_new).
        new_only = QCheckBox(tr("series_new_only"))
        new_only.setToolTip(tr("series_new_only_hint"))
        new_only.setAccessibleDescription(tr("series_new_only_hint"))
        f.addRow("", new_only)
        another = _another_choice(f) if enabled(self.settings, "recording") else None
        # Paired with a server at home that serves this source: the rule
        # kept there, which records it while this computer is off
        # (mw_home_server) - ticked by default.
        on_server = None
        paired = getattr(self, "_hs_paired", lambda: None)()
        if paired is not None and self._hs_takes(str(self._rec_source().get("source") or "")):
            on_server = QCheckBox(tr("hs_series_on_server", name=paired.name))
            on_server.setChecked(True)
            f.addRow("", on_server)
        # What it records: which goes first when the account holds one of
        # two (core/rec_priority.py).
        opts = self._series_options_rows(f, None)
        hint = QLabel()
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{P['muted2']}; font-size:11px;")
        f.addRow(hint)

        def say(_on: bool = False) -> None:
            on = remind_btn.isChecked()
            d.setWindowTitle(tr("series_remind_title" if on else "series_title"))
            hint.setText(tr("at_series_hint" if box_btn.isChecked()
                            else "series_remind_hint" if on else "series_hint"))
            # The box's own rule has its own duplicate settings.
            new_only.setVisible(not box_btn.isChecked())
            if another is not None:
                another.setVisible(new_only.isChecked() and not on and not box_btn.isChecked())
            # A reminder or the box's rule records nothing here.
            opts.shown(not on and not box_btn.isChecked()
                       and not (on_server is not None and on_server.isChecked()))
            if on_server is not None:
                on_server.setVisible(not on and not box_btn.isChecked())

        new_only.toggled.connect(say)
        remind_btn.toggled.connect(say)
        box_btn.toggled.connect(say)
        if on_server is not None:
            on_server.toggled.connect(say)
        say()
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        if not d.exec():
            return None
        if box_btn.isChecked():
            self._autotimer_for(text.text(), kind.currentData(),
                                ch if where.currentData() == series_rules.THIS else None,
                                parent or self)
            return None
        what = series_rules.REMIND if remind_btn.isChecked() else series_rules.RECORD
        selection = None
        if (what == series_rules.RECORD and new_only.isChecked()
                and another is not None and enabled(self.settings, "recording")):
            selection = another.isChecked()
        rule = series_rules.make_rule(
            text.text(), kind.currentData(),
            ch if where.currentData() == series_rules.THIS else None, what,
            new_only=new_only.isChecked(), try_another=selection is True)
        if rule is None:
            return None

        def here() -> dict | None:
            kept = self.series_rules.add(rule, preserve_try_another=selection is None)
            if kept is None:
                return None
            if what == series_rules.RECORD:
                self._series_options_keep(kept["id"], opts)
                kept = self.series_rules.get(kept["id"]) or kept
            log.info("[series] rule: %s %s %r on %s", series_rules.action(kept),
                     kept["kind"], for_log(kept["text"]),
                     series_rules.rule_key(kept) or "any channel")
            self._show_toast(tr("series_remind_added" if what == series_rules.REMIND
                                else "series_added", title=kept["text"]), 4000)
            self._check_series_rules()
            return kept
        if what == series_rules.RECORD and on_server is not None and on_server.isChecked():
            # On the server: sent, and said once it is kept there - or kept
            # here, should the person say so when it is not.
            self._hs_rule(rule["kind"], rule["text"],
                          ch if where.currentData() == series_rules.THIS else None,
                          new_only.isChecked(), here, try_another=selection)
            return {"id": "", "text": rule["text"], "kind": rule["kind"], "server": True}
        return here()

    def _series_options_rows(self, form, rule: dict | None) -> "_RuleOptions":
        """The rows of what a recording rule does with what it records - its
        priority, how many of them it keeps - added to *form*, filled from
        *rule* (None: a new one)."""
        from .mw_recording import priority_box
        lbl = QLabel(tr("rec_priority"))
        box = priority_box(rec_priority.of(rule or {}))
        lbl.setBuddy(box)
        form.addRow(lbl, box)
        # How many of its recordings it keeps (core/rec_retention.py).
        keep_lbl = QLabel(tr("series_keep"))
        keep = QComboBox()
        keep.addItem(tr("series_keep_all"), "")
        for n in rec_retention.LATEST_CHOICES:
            keep.addItem(tr("series_keep_latest", n=n), f"{rec_retention.LATEST}:{n}")
        for n in rec_retention.DAYS_CHOICES:
            keep.addItem(tr("stats_days", n=n), f"{rec_retention.DAYS}:{n}")
        now = rec_retention.limit_of(rule or {})
        code = f"{now[0]}:{now[1]}" if now else ""
        if now is not None and keep.findData(code) < 0:
            keep.addItem(keep_words(now), code)     # one a backup or a hand edit brought
        keep.setCurrentIndex(max(0, keep.findData(code)))
        keep.setAccessibleName(tr("series_keep"))
        keep.setToolTip(tr("series_keep_hint"))
        keep.setAccessibleDescription(tr("series_keep_hint"))
        keep_lbl.setBuddy(keep)
        form.addRow(keep_lbl, keep)
        return _RuleOptions([(lbl, box), (keep_lbl, keep)], box, keep)

    def _series_options_keep(self, rule_id: str, opts: "_RuleOptions") -> None:
        """What the rule editor says of rule *rule_id* kept: its priority -
        the recordings it has scheduled that have not started carry it from
        now on - and how many of its recordings it keeps (applied as its
        next one is done)."""
        level = int(opts.priority.currentData())
        self.series_rules.set_priority(rule_id, level)
        self.series_rules.set_keep(rule_id, opts.limit())
        for j in list(self.rec.jobs):
            if j.get("rule") == rule_id and j.get("status") == "scheduled":
                self.rec.set_priority(j["id"], level)

    def _edit_series_rule(self, rule_id: str, parent=None) -> bool:
        """Settings > Recording's Edit… on a recording rule: what it does
        with what it records. Whether it was kept."""
        rule = self.series_rules.get(rule_id)
        if rule is None or series_rules.action(rule) != series_rules.RECORD:
            return False
        d = QDialog(parent or self)
        d.setWindowTitle(tr("series_title"))
        d.setMinimumWidth(380)
        f = QFormLayout(d)
        f.setSpacing(10)
        name = QLabel(self._series_rule_label(rule))
        name.setTextFormat(Qt.TextFormat.PlainText)     # the guide's words
        name.setWordWrap(True)
        f.addRow(name)
        another = None
        opted = series_rules.try_another(rule)
        if series_rules.new_only(rule) and (opted or enabled(self.settings, "recording")):
            another = _another_choice(f, rule)
        opts = self._series_options_rows(f, rule)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        if not d.exec():
            return False
        self._series_options_keep(rule_id, opts)
        if (another is not None and another.isChecked() != opted
                and (opted or enabled(self.settings, "recording"))
                and self.series_rules.set_try_another(rule_id, another.isChecked())):
            self._check_series_rules()
        log.info("[series] rule %s: priority %d, keeps %s", rule_id,
                 int(opts.priority.currentData()), opts.limit() or "every recording")
        return True

    def _autotimer_offered(self) -> bool:
        """Whether the source is a box whose AutoTimer can take a rule: an
        Enigma2 box not known to be without the plugin."""
        at = getattr(self.client, "autotimer", None)
        return callable(at) and at().present is not False

    def _autotimer_for(self, text: str, kind: str, ch: dict | None, parent) -> None:
        """The box's AutoTimer editor, filled from "Record series…": the
        words, exact or contained, this channel or any; the box's answer
        said once it took the rule."""
        from ..providers import autotimer as at
        from .autotimer_ui import AutoTimerDialog
        words = " ".join((text or "").split())
        rule = at.Rule(match=words, name=words,
                       search_type=at.EXACT if kind == series_rules.EXACT else at.PARTIAL)
        if ch is not None and hasattr(self.client, "service_ref"):
            sref = self.client.service_ref(ch.get("stream_id"))
            if sref:
                rule.services = [sref]
        d = AutoTimerDialog(parent, self.client, self.pool, rule)
        if d.exec():
            log.info("[series] a rule set on the box's AutoTimer: %s", for_log(d.value().match))
            self._show_toast(tr("at_saved", name=d.value().label), 4000)
            self._check_series_rules()
        d.deleteLater()

    def _series_conn_limit(self) -> int | None:
        """The source in use's limit, the person's own first (mw_connections);
        the client's alone where the window counts no connections."""
        limit = getattr(self, "_conn_limit", None)
        if callable(limit):
            return limit()
        return getattr(self.client, "max_connections", None)

    def _series_channel_name(self, ch: dict) -> str:
        """A channel's name as the live list shows it (a rename included),
        whatever list is on screen."""
        base = str(ch.get("name") or ch.get("title") or "?")
        key = self._item_key(ch)
        if key is None:
            return base
        try:
            return self.channel_ov.display_name("live", key, base)
        except Exception:
            return base

    def _series_rule_label(self, rule: dict) -> str:
        """A rule as the Settings list says it."""
        word = rule.get("kind") == series_rules.WORD
        text = rule.get("text") or ""
        if rule.get("scope") == series_rules.THIS:
            name = self._series_channel_name(rule.get("channel") or {})
            label = (tr("series_row_word_on", word=text, channel=name) if word
                     else tr("series_row_title_on", title=text, channel=name))
        else:
            label = (tr("series_row_word_any", word=text) if word
                     else tr("series_row_title_any", title=text))
        if series_rules.new_only(rule):
            label = f"{label} · {tr('series_new_only')}"
        if series_rules.action(rule) == series_rules.REMIND:
            return tr("series_row_remind", rule=label)
        if series_rules.try_another(rule):
            label = f"{label} · {tr('series_try_another')}"
        level = rec_priority.of(rule)
        if level != rec_priority.NORMAL:
            from .mw_recording import priority_words
            label = f"{label} · {tr('rec_priority')}: {priority_words(level)}"
        limit = rec_retention.limit_of(rule)
        if limit is not None:
            label = f"{label} · {tr('series_keep')}: {keep_words(limit)}"
        return label

    def _delete_series_rule(self, rule_id: str) -> None:
        """Drop a rule, and the recordings it scheduled that have not
        started: they were its, nobody asked for them one by one."""
        if not self.series_rules.remove(rule_id):
            return
        for j in list(self.rec.jobs):
            if j.get("rule") == rule_id and j.get("status") == "scheduled":
                self.rec.cancel(j["id"])
        # A reminder rule's reminders still to come go with it.
        reminders = getattr(self, "reminders", None)
        if reminders is not None:
            reminders.remove_rule(rule_id, time.time())
        log.info("[series] rule %s deleted", rule_id)

    # -- the check --------------------------------------------------------

    def _check_series_rules(self) -> None:
        """Look through the guide for what the rules ask for. Runs when the
        guide is in, with the guide's own check and after a rule is added;
        one look at a time (another asked meanwhile runs after it)."""
        from . import rec_showings
        rec_showings.request(self)
        store = getattr(self, "series_rules", None)
        guide = getattr(self, "xmltv", None)
        if store is None or guide is None or not store.rules():
            return
        if not guide.is_loaded():
            # Its load runs this again when the guide is in.
            ensure = getattr(self, "_ensure_xmltv_loaded", None)
            if ensure is not None:
                ensure()
            return
        if getattr(self, "_series_busy", False):
            self._series_again = True
            return
        rules = store.rules()
        keep = (self._catalog_filter("live")
                if any(r.get("scope") == series_rules.ANY for r in rules)
                else None)
        self._series_busy = True
        self._series_again = False
        self._series_ctx = (self.client, guide, store)
        # The guide offset (Settings, and a source's own with Nerd), as the
        # detail panel's times have it: a programme airs that much later.
        shift = self._epg_delay_minutes() * 60
        # The recordings on the disk, looked at off the window's thread -
        # only for a rule that wants new episodes alone.
        on_disk = (partial(episodes_on_disk, self.rec.directory())
                   if any(series_rules.new_only(r) for r in rules) else None)
        run_async(self.pool, _find, self._series_found, self._series_failed,
                  self.client, guide, rules, keep, time.time(), shift,
                  str(self._rec_source().get("source") or ""), on_disk)

    def _series_failed(self, err) -> None:
        log.info("[series] the look through the guide failed: %s", err)
        self._series_next()

    def _series_found(self, found) -> None:
        try:
            client, guide, store = self._series_ctx
            if (client is self.client and guide is self.xmltv
                    and store is self.series_rules):
                self._series_schedule(found or [])
            else:
                self._series_again = True      # another source meanwhile
        except Exception as e:
            log.warning("[series] scheduling failed: %s", e)
        self._series_next()

    def _series_next(self) -> None:
        self._series_busy = False
        if getattr(self, "_series_again", False):
            self._series_again = False
            QTimer.singleShot(0, self._check_series_rules)

    def _series_remind(self, found: list, now: float) -> int:
        """Set a reminder for each airing a reminder rule found that has
        none yet - at the programme's start, no padding; one the guide moved
        follows it. The number set."""
        store, reminders = self.series_rules, getattr(self, "reminders", None)
        if reminders is None:
            return 0
        rules = store.rules()
        remind = series_rules.of_action(rules, series_rules.REMIND)
        on_disk = set(getattr(found, "on_disk", None) or ())
        found = [a for a in found if a.rule in remind]
        moved = []
        for r, a in series_rules.remind_retimed(found, reminders.all(), now):
            reminders.move(r.get("stream_id"), r.get("start"), a.start, a.stop)
            moved.append(series_rules.Plan(a, a.start, a.stop))
        taken = series_rules.taken_for(store.taken(), remind)
        # A rule that wants new episodes alone: none shown before, none it
        # reminded of already, none recorded on the disk.
        found = series_rules.only_new(found, rules, store.had(), on_disk)
        new = series_rules.remind_plan(found, reminders.all(), taken, now)
        for a in new:
            reminders.add(a.channel, a.title, a.start, rule=a.rule, stop=a.stop)
            if a.episode:
                store.note_episodes(a.rule, [a.episode])
        if moved or new:
            store.remember(moved + [series_rules.Plan(a, a.start, a.stop) for a in new], now)
        if new:
            log.info("[series] %d reminder(s) set", len(new))
            self._flash_status(tr("series_reminded_n", n=len(new)))
        return len(new)

    def _series_said_box(self, airings: list) -> None:
        """Say once per programme that the box records it, not the app."""
        said = getattr(self, "_series_box_said", None)
        if said is None:
            said = self._series_box_said = set()
        new = set()
        for a in airings:
            key = a if isinstance(a, tuple) else (a.key, float(a.start))
            if key not in said:
                new.add(key)
        if not new:
            return
        said.update(new)
        log.info("[series] %d airing(s) left to the box's AutoTimer", len(new))
        self._flash_status(tr("at_left_to_box_n", n=len(new)))

    def _series_schedule(self, found: list) -> int:
        """Schedule what the rules found and is not recorded yet, and set
        the reminders the reminder rules ask for; the number of recordings
        added (core/series_plan.schedule - the server's recorder schedules
        the same way while no window runs)."""
        store = self.series_rules
        now = time.time()
        try:
            self._series_remind(found, now)
        except Exception as e:
            log.warning("[series] reminders not set: %s", e)
        # What the server scheduled or records meanwhile, known first:
        # nothing twice.
        self.rec.refresh_shared()
        later = links_later(self.client)
        accounts = getattr(self, "_conn_accounts", dict)()
        alternative_limit = None
        from . import rec_showings
        resolve = rec_showings.automatic(self)
        if resolve or any(series_rules.try_another(r) for r in store.rules()):
            accounts, alternative_limit = rec_showings.capacity(self, self._rec_source().get("source", ""))
        done = series_plan.schedule(
            found, self.rec, store, self.settings, later=later,
            max_connections=self._series_conn_limit(), accounts=accounts, alternative_limit=alternative_limit,
            enforce_capacity=resolve,
            name_of=self._series_channel_name,
            extra_of=lambda ch: self._rec_extra(ch, later=later), now=now)
        self._series_said_box([(str(j.get("stream_key") or ""), float(j.get("prog_start") or 0))
                               for j in done.to_box])
        self._series_said_box(done.boxed)
        if resolve and done.left_out and not done.blocked:
            rec_showings.request(self, done.left_out)
        # Say why a saved rule left programmes unscheduled, once per change.
        missed = tuple((a.rule, a.key, a.start, why) for a, why in done.left_out)
        issue = (done.blocked, missed)
        notes = [tr("series_scheduled_n", n=len(done.added))] if done.added else []
        if enabled(self.settings, "recording") and issue != getattr(self, "_series_issue", None):
            self._series_issue = issue
            if done.blocked:
                notes.append(tr("series_blocked_full" if done.blocked == series_plan.FOLDER_FULL
                                else "series_blocked_tool"))
            if missed:
                notes.append(tr("series_conflict_n", n=len(missed)))
        if notes:
            self._flash_status(" · ".join(notes))
        return len(done.added)
