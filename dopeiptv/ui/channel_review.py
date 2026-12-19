"""Review local channel variants. The caller persists only an accepted draft."""
from __future__ import annotations

import time
from collections.abc import Iterator, Sequence

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QShowEvent
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListView,
    QTabWidget, QVBoxLayout, QWidget,
)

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
    sid = row.get("stream_id")
    if type(sid) is int and sid.bit_length() <= 128:
        sid = str(sid)
    if isinstance(sid, str) and len(sid) <= 64 and sid.isascii() and sid.isdigit():
        return f"{name} · #{sid}"
    return name


class _Rows(QAbstractListModel):
    """Borrow the provider rows. Only the group list has checkboxes."""

    toggled = pyqtSignal(int, bool)

    def __init__(self, view: QListView, choices: dict[str, str] | None = None) -> None:
        super().__init__(view)
        self.items: Sequence[Group | dict] = ()
        self.choices = choices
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
        if role == Qt.ItemDataRole.CheckStateRole and isinstance(item, Group):
            checked = self.choices is not None and item.key in self.choices
            return Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole,
                        Qt.ItemDataRole.ToolTipRole):
            return None
        text = (f"{_name(item.name)}  ({len(item.rows)})" if isinstance(item, Group)
                else _channel(item))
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
                 choices: dict[str, str], missing: list[dict] | None, source_name: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("variants_review").rstrip("…."))
        self.resize(800, 540)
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
        self.help = _label()
        first.addWidget(self.help)
        self.empty = _label()
        first.addWidget(self.empty)
        self.columns = QWidget()
        split = QHBoxLayout(self.columns)
        split.setContentsMargins(0, 0, 0, 0)
        first.addWidget(self.columns, 1)
        self.groups = _list(tr("variants_group"))
        self.members = _list(tr("variants_default"))
        self._matches = _Rows(self.groups, self._draft)
        self._members = _Rows(self.members)
        for view in (self.groups, self.members):
            column = QVBoxLayout()
            column.addWidget(_label(view.accessibleName()))
            column.addWidget(view, 1)
            split.addLayout(column, 1)
        self.warning = _label(tr("variants_manual"))
        self.warning.setStyleSheet(f"color: {P['muted']};")
        first.addWidget(self.warning)
        guide = QWidget()
        self.tabs.addTab(guide, tr("variants_missing", count="—" if missing is None else len(missing)))
        second = QVBoxLayout(guide)
        self.guide_empty = _label()
        second.addWidget(self.guide_empty)
        self.channels = _list(self.tabs.tabText(1))
        self._channels = _Rows(self.channels)
        second.addWidget(self.channels, 1)
        buttons = QDialogButtonBox()
        self.save = buttons.addButton(tr("common_save"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.save.setObjectName("Primary")
        self.cancel = buttons.addButton(tr("common_cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        layout.addWidget(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.groups.selectionModel().currentChanged.connect(self._show_group)
        self.members.selectionModel().currentChanged.connect(self._prefer)
        self._matches.toggled.connect(self._toggle)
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
        self.save.setEnabled(self._draft != self.choices)
        self.help.setText(tr("variants_limit", count=MAX_CHOICES)
                          if len(self._draft) >= MAX_CHOICES else tr("variants_help"))

    def _focus_list(self) -> None:
        if self._timer.isActive():
            self._focus_pending = True
            return
        view = self.groups if self.tabs.currentIndex() == 0 else self.channels
        if view.isVisible():
            view.setFocus(Qt.FocusReason.TabFocusReason)

    def _show_group(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        group = self._matches.items[index.row()]
        self._group = group
        self.warning.setVisible(group.manual_only)
        self._members.replace(group.rows)
        target = self._preferred.get(group.key)
        row = 0
        if target is not None:
            row = next((i for i, r in enumerate(group.rows) if str(r["stream_id"]) == target), 0)
        # Merely visiting a group must not rewrite a stale saved choice.
        self._preferred[group.key] = str(group.rows[row]["stream_id"])
        with QSignalBlocker(self.members.selectionModel()):
            self.members.setCurrentIndex(self._members.index(row))

    def _prefer(self, index: QModelIndex) -> None:
        group = self._group
        if group is None or not index.isValid():
            return
        sid = str(group.rows[index.row()]["stream_id"])
        self._preferred[group.key] = sid
        if group.key in self._draft:
            self._draft[group.key] = sid
            self._changed()

    def _toggle(self, row: int, checked: bool) -> None:
        self.groups.setCurrentIndex(self._matches.index(row))
        group = self._matches.items[row]
        if checked:
            self._draft[group.key] = self._preferred[group.key]
        else:
            self._draft.pop(group.key, None)
        self._changed()

    def _filter(self) -> None:
        self._timer.stop()
        self._focus_pending = False
        terms = words(self.field.text())
        source = self._groups if self.tabs.currentIndex() == 0 else self._missing or []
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
                else:
                    self.channels.hide()
                    label = self.guide_empty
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
        else:
            self._channels.replace(hits)
            self.channels.setVisible(bool(hits))
            key = ("variants_no_guide" if self._missing is None else
                   "mitt_nothing" if self._missing else "variants_none_missing")
            self.guide_empty.setText(tr(key))
            self.guide_empty.setVisible(not hits)
            if hits:
                self.channels.setCurrentIndex(self._channels.index(0))

    def accept(self) -> None:
        self.choices = dict(self._draft)
        super().accept()
