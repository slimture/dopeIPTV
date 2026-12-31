"""Review local channel variants. The caller persists only an accepted draft."""
from __future__ import annotations

import time
from collections.abc import Iterator, Sequence

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QShowEvent
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListView,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from ..core import channel_variants as variants
from ..core.channel_variants import MAX_CHOICES, Group
from ..core.log import redact_text
from ..core.palette_match import fold, words
from ..i18n import tr
from .theme import P
from .widgets import plain_text


def _name(value: object) -> str:
    if not isinstance(value, str) or "://" in value or "@" in value:
        return "…"
    return redact_text(" ".join(value[:256].split())) or "…"


def _channel(row: dict) -> str:
    name = _name(row.get("name"))
    if row.get("_variant_source"):
        name += " · " + _name(row["_variant_source"])
    sid = row.get("stream_id")
    if type(sid) is int and sid.bit_length() <= 128:
        sid = str(sid)
    if isinstance(sid, str) and len(sid) <= 64 and sid.isascii() and sid.isdigit():
        return f"{name} · #{sid}"
    return name


class _Rows(QAbstractListModel):
    """Borrow the provider rows. Only the group list has checkboxes."""

    toggled = pyqtSignal(int, bool)

    def __init__(self, view: QListView, choices: dict[str, str] | None = None,
                 evidence: variants.Evidence | None = None) -> None:
        super().__init__(view)
        self.items: Sequence[Group | dict] = ()
        self.choices = choices
        self.evidence = evidence
        self.mode = variants.MANUAL
        self.categories: dict[str, str] = {}
        view.setModel(self)

    def replace(self, items: Sequence[Group | dict]) -> None:
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.items)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or index.row() >= len(self.items):
            return None
        item = self.items[index.row()]
        if (role == Qt.ItemDataRole.CheckStateRole and isinstance(item, Group)
                and self.choices is not None):
            choice = self.choices.get(item.key)
            checked = (variants.automatic(item, self.mode) if choice is None
                       else choice != variants.SEPARATE)
            return Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole,
                        Qt.ItemDataRole.ToolTipRole):
            return None
        text = (f"{_name(item.name)}  ({len(item.rows)})" if isinstance(item, Group)
                else _channel(item))
        if self.categories and isinstance(item, dict):
            place = item.get("category_name") or self.categories.get(str(item.get("category_id")))
            if place:
                text += " · " + _name(place)
        if self.evidence is not None and isinstance(item, dict):
            seen = self.evidence.for_row(item)
            if seen.height:
                text += " · " + tr("variants_last_size", width=seen.width, height=seen.height)
            if seen.starts:
                text += " · " + tr("variants_counts", starts=seen.starts,
                                    fails=seen.fails, drops=seen.drops)
        return plain_text(text) if role == Qt.ItemDataRole.ToolTipRole else text

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.isValid() and self.choices is not None:
            group = self.items[index.row()]
            if len(self.choices) < MAX_CHOICES or group.key in self.choices:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index: QModelIndex, value: object, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if (role != Qt.ItemDataRole.CheckStateRole
                or not self.flags(index) & Qt.ItemFlag.ItemIsUserCheckable):
            return False
        self.toggled.emit(index.row(), value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value))
        self.dataChanged.emit(index, index, [role])
        return True


def _label(text: str = "") -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


def _list(name: str) -> QListView:
    view = QListView()
    view.setAccessibleName(name)
    view.setUniformItemSizes(True)
    view.setLayoutMode(QListView.LayoutMode.Batched)
    view.setBatchSize(500)
    view.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    view.setStyleSheet(f"""
        QListView {{ background: {P['bg']}; border: 1px solid {P['border_in']}; border-radius: 6px;
                     selection-color: {P['text']}; selection-background-color: {P['sel']}; }}
        QListView:focus {{ border-color: {P['text2']}; }}
        QListView::item {{ padding: 7px; }}
        QListView::item:hover {{ background: {P['hover']}; }}
        QListView::item:selected {{ background: {P['nav_tint']}; color: {P['nav_ink']}; }}
        QListView::indicator:unchecked {{ border: 1px solid {P['text2']}; border-radius: 3px; }}
    """)
    return view


class ChannelReview(QDialog):
    """Select a preferred channel independently of opting in to grouping."""

    def __init__(self, parent: QWidget | None, rows: list[dict], groups: list[Group],
                 choices: dict[str, str], missing: list[dict] | None, source_name: str, *,
                 mode: str = variants.MANUAL, evidence: variants.Evidence | None = None,
                 findings: dict[str, list[dict]] | None = None, compare: bool = False,
                 categories: dict[str, str] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("variants_compare" if compare else "variants_review").rstrip("…."))
        self.resize(820, 580)
        self.compare = compare
        self._categories = categories or {}
        self.mode = mode
        self.picked: dict | None = None
        self._evidence = evidence or variants.Evidence()
        self._findings = findings if findings is not None else variants.checks(rows, groups, self._evidence)
        self.choices = dict(choices)
        self._draft = dict(choices)
        self._preferred = dict(choices)
        self._groups = groups
        self._missing = missing
        self._group: Group | None = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._more)
        self._cache: dict[int, str] = {}

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        scope = "variants_scope_one" if len(rows) == 1 else "variants_scope"
        layout.addWidget(_label(tr(scope, source=_name(source_name), count=len(rows))))
        self.field = QLineEdit()
        self.field.setPlaceholderText(tr("epg_filter_channels"))
        self.field.setAccessibleName(tr("epg_filter_channels"))
        self.field.setClearButtonEnabled(True)
        layout.addWidget(self.field)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        page = QWidget()
        self.tabs.addTab(page, tr("variants_matches", count=len(groups)))
        first = QVBoxLayout(page)
        line = QHBoxLayout()
        first.addLayout(line)
        self.priority = QComboBox()
        label = tr("variants_default" if compare else "variants_mode")
        self.priority.setAccessibleName(label)
        line.addWidget(_label(label))
        if not compare:
            self.priority.addItem(tr("variants_by_hand"), variants.MANUAL)
        self.priority.addItem(tr("variants_by_quality"), variants.PICTURE)
        self._has_health = any(v.starts for v in self._evidence.observations.values())
        if not compare or self._has_health:
            self.priority.addItem(tr("variants_by_stability"), variants.STABLE)
        self.priority.addItem(tr("variants_by_source" if compare else "variants_by_order"), variants.ORDER)
        self.priority.setCurrentIndex(self.priority.findData(mode))
        line.addWidget(self.priority, 1)
        self.help = _label()
        first.addWidget(self.help)
        self.empty = _label()
        first.addWidget(self.empty)
        self.columns = QWidget()
        split = QHBoxLayout(self.columns)
        split.setContentsMargins(0, 0, 0, 0)
        first.addWidget(self.columns, 1)
        self.groups = _list(tr("variants_compare" if compare else "variants_group"))
        self.members = _list(tr("variants_default"))
        self._matches = _Rows(self.groups, None if compare else self._draft)
        self._matches.mode = mode
        self._members = _Rows(self.members, evidence=self._evidence)
        for view in (self.groups, self.members):
            column = QVBoxLayout()
            column.addWidget(_label(view.accessibleName()))
            column.addWidget(view, 1)
            split.addLayout(column, 1)
        self.warning = _label(tr("variants_manual"))
        self.warning.setStyleSheet(f"color: {P['muted']};")
        first.addWidget(self.warning)
        self.restore = QPushButton(tr("variants_use_auto"))
        self.restore.setAutoDefault(False)
        self.restore.clicked.connect(self._restore)
        first.addWidget(self.restore, 0, Qt.AlignmentFlag.AlignRight)
        guide = QWidget()
        self.tabs.addTab(guide, tr("variants_missing", count="—" if missing is None else len(missing)))
        second = QVBoxLayout(guide)
        self.guide_empty = _label()
        second.addWidget(self.guide_empty)
        self.channels = _list(self.tabs.tabText(1))
        self._channels = _Rows(self.channels)
        second.addWidget(self.channels, 1)
        report = QWidget()
        self.tabs.addTab(report, tr("variants_checks"))
        third = QVBoxLayout(report)
        third.addWidget(_label(tr("variants_report_help")))
        self.issue = QComboBox()
        self.issue.setAccessibleName(tr("variants_checks"))
        available = {"playback": self._has_health,
                     "size": any(v.height for v in self._evidence.observations.values())}
        for key, entries in self._findings.items():
            count = str(len(entries)) if available.get(key, True) else "—"
            self.issue.addItem(f"{tr('variants_' + key)} ({count})", key)
        self.issue.setCurrentIndex(next((i for i, entries in enumerate(self._findings.values())
                                         if entries), 0))
        third.addWidget(self.issue)
        self.issue_empty = _label()
        third.addWidget(self.issue_empty)
        self.issues = _list(tr("variants_checks"))
        self._issues = _Rows(self.issues, evidence=self._evidence)
        third.addWidget(self.issues, 1)
        third.addWidget(_label(tr("variants_observed_help" if self._evidence.observations
                                  else "variants_no_observations")))
        if compare:
            self.tabs.setTabVisible(1, False)
            self.tabs.setTabVisible(2, False)
        buttons = QDialogButtonBox()
        self.save = buttons.addButton(tr("btn_play" if compare else "common_save"),
                                      QDialogButtonBox.ButtonRole.AcceptRole)
        self.save.setObjectName("Primary")
        self.cancel = buttons.addButton(tr("common_cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        layout.addWidget(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.groups.selectionModel().currentChanged.connect(self._show_group)
        self.members.selectionModel().currentChanged.connect(self._prefer)
        self._matches.toggled.connect(self._toggle)
        self.priority.currentIndexChanged.connect(self._mode_changed)
        self.issue.currentIndexChanged.connect(self._filter)
        self.tabs.currentChanged.connect(self._filter)
        self.field.textChanged.connect(self._filter)
        self.field.returnPressed.connect(self._focus_list)
        self._changed()
        self._filter()
        self.field.setFocus()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        # QDialogButtonBox defaults to Save on show. Enter in the filter
        # should go to the list, never save it.
        self.save.setDefault(False)

    def _changed(self) -> None:
        mode = self.priority.currentData()
        group = self._group
        self.restore.setVisible(bool(group and variants.automatic(group, mode)
                                     and group.key in self._draft))
        if self.compare:
            self.save.setEnabled(bool(group and self.members.currentIndex().isValid()))
            self.help.setText(tr("variants_compare_help"))
            return
        self.save.setEnabled(self._draft != self.choices or mode != self.mode)
        if len(self._draft) >= MAX_CHOICES:
            self.help.setText(tr("variants_limit", count=MAX_CHOICES))
        elif mode == variants.MANUAL:
            self.help.setText(tr("variants_help"))
        else:
            text = tr("variants_auto_help")
            if mode == variants.STABLE and not self._has_health:
                text += " " + tr("variants_no_observations")
            self.help.setText(text)

    def _mode_changed(self) -> None:
        self._matches.mode = self.priority.currentData()
        self._preferred = dict(self._draft)
        self.groups.viewport().update()
        self._show_group(self.groups.currentIndex())
        self._changed()

    def _restore(self) -> None:
        if self._group is not None:
            self._draft.pop(self._group.key, None)
            self._preferred.pop(self._group.key, None)
            self.groups.viewport().update()
            self._show_group(self.groups.currentIndex())

    def _focus_list(self) -> None:
        if self._timer.isActive():
            self._focus_pending = True
            return
        view = (self.groups, self.channels, self.issues)[self.tabs.currentIndex()]
        if view.isVisible():
            view.setFocus(Qt.FocusReason.TabFocusReason)

    def _show_group(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        group = self._matches.items[index.row()]
        self._group = group
        self.warning.setText(tr("variants_loose" if group.loose else "variants_manual"))
        self.warning.setVisible(group.manual_only)
        # Where each one is, when that is what tells them apart.
        self._members.categories = (self._categories if group.loose and len(
            {str(r.get("category_id")) for r in group.rows}) > 1 else {})
        self._members.replace(group.rows)
        target = self._preferred.get(group.key)
        if target in (None, variants.SEPARATE) and variants.automatic(group, self._matches.mode):
            target = variants.recommend(group, self._matches.mode, self._evidence)
        row = 0
        if target is not None:
            row = next((i for i, r in enumerate(group.rows) if str(r["stream_id"]) == target), 0)
        # Merely visiting a group must not rewrite a stale saved choice.
        self._preferred[group.key] = str(group.rows[row]["stream_id"])
        with QSignalBlocker(self.members.selectionModel()):
            self.members.setCurrentIndex(self._members.index(row))
        self._changed()

    def _prefer(self, index: QModelIndex) -> None:
        group = self._group
        if group is None or not index.isValid():
            return
        sid = str(group.rows[index.row()]["stream_id"])
        self._preferred[group.key] = sid
        if (not self.compare and self.groups.currentIndex().data(Qt.ItemDataRole.CheckStateRole)
                == Qt.CheckState.Checked and (group.key in self._draft or len(self._draft) < MAX_CHOICES)):
            self._draft[group.key] = sid
            self._changed()

    def _toggle(self, row: int, checked: bool) -> None:
        self.groups.setCurrentIndex(self._matches.index(row))
        group = self._matches.items[row]
        if variants.automatic(group, self._matches.mode) and not checked:
            self._draft[group.key] = variants.SEPARATE
        elif checked:
            self._draft[group.key] = self._preferred[group.key]
        else:
            self._draft.pop(group.key, None)
        self._changed()

    def _filter(self) -> None:
        self._timer.stop()
        self._focus_pending = False
        terms = words(self.field.text())
        source = (self._groups, self._missing or [], self._findings.get(self.issue.currentData(), []))[
            self.tabs.currentIndex()]
        if not terms:
            self._pending = iter(())
            self._show_hits(source)
            return
        self._pending = self._scan(source, terms)
        self._more()

    def _scan(self, source: Sequence[Group | dict], terms: list[str]) -> Iterator[None]:
        # Yield between individual channels, even in one unusually large group.
        hits = []
        deadline = time.monotonic() + 0.005
        for entry in source:
            for row in entry.rows if isinstance(entry, Group) else (entry,):
                if time.monotonic() >= deadline:
                    yield
                    deadline = time.monotonic() + 0.005
                text = self._cache.get(id(row))
                if text is None:
                    text = self._cache[id(row)] = fold(_channel(row))
                if all(word in text for word in terms):
                    hits.append(entry)
                    break
        self._show_hits(hits)

    def _more(self) -> None:
        try:
            next(self._pending)
        except StopIteration:
            self._timer.stop()
            if self._focus_pending and self.field.hasFocus():
                self._focus_list()
        else:
            if not self._timer.isActive():
                if self.tabs.currentIndex() == 0:
                    self.columns.hide()
                    self.warning.hide()
                    label = self.empty
                elif self.tabs.currentIndex() == 1:
                    self.channels.hide()
                    label = self.guide_empty
                else:
                    self.issues.hide()
                    label = self.issue_empty
                label.setText(tr("sa_searching"))
                label.show()
                self._timer.start(1)

    def _show_hits(self, hits: Sequence[Group | dict]) -> None:
        if self.tabs.currentIndex() == 0:
            self._matches.replace(hits)
            self.columns.setVisible(bool(hits))
            self.empty.setText(tr("variants_none"))
            self.empty.setVisible(not hits)
            if hits:
                row = next((i for i, group in enumerate(hits) if group is self._group), 0)
                self.groups.setCurrentIndex(self._matches.index(row))
            else:
                self._group = None
                self.warning.hide()
                self._members.replace(())
                self._changed()
        elif self.tabs.currentIndex() == 1:
            self._channels.replace(hits)
            self.channels.setVisible(bool(hits))
            key = ("variants_no_guide" if self._missing is None else
                   "mitt_nothing" if self._missing else "variants_none_missing")
            self.guide_empty.setText(tr(key))
            self.guide_empty.setVisible(not hits)
            if hits:
                self.channels.setCurrentIndex(self._channels.index(0))
        else:
            self._issues.replace(hits)
            self.issues.setVisible(bool(hits))
            self.issue_empty.setText(tr("mitt_nothing"))
            self.issue_empty.setVisible(not hits)
            if hits:
                self.issues.setCurrentIndex(self._issues.index(0))

    def accept(self) -> None:
        if self.compare:
            index = self.members.currentIndex()
            if self._group is None or not index.isValid() or self._timer.isActive():
                return
            self.picked = self._group.rows[index.row()]
        self.mode = self.priority.currentData()
        self.choices = dict(self._draft)
        super().accept()
