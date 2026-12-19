"""Sport filters and explicit, profile-local choices for following teams and leagues."""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from ..core import privacy
from ..core import sport_watch as watch
from ..i18n import tr
from . import message_box


def _label(key: str) -> QLabel:
    label = QLabel(tr(key))
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class WatchEditor(QDialog):
    """The favourite alone is the default. Neither automation is implicit."""

    def __init__(self, parent, prefs: watch.Preferences, term: str, index: int, kids: bool):
        super().__init__(parent)
        self.setWindowTitle(tr("sport_manage"))
        self.prefs = prefs
        self.index = index
        self.kids = kids
        old = prefs.watches[index] if index >= 0 else watch.Watch(term)
        layout = QVBoxLayout(self)
        layout.addWidget(_label("sport_save_hint"))
        self.term = QLineEdit(old.term)
        self.term.setMaxLength(watch.MAX_TERM)
        self.term.setAccessibleName(tr("sport_term"))
        self.term.setPlaceholderText(tr("sport_term"))
        self.term.setClearButtonEnabled(True)
        self.kind = QComboBox()
        self.kind.setAccessibleName(tr("sport_manage"))
        self.kind.addItem(tr("sport_team"), "team")
        self.kind.addItem(tr("sport_league"), "league")
        self.kind.setCurrentIndex(int(old.kind == "league"))
        top = QHBoxLayout()
        top.addWidget(self.kind)
        top.addWidget(self.term, 1)
        layout.addLayout(top)
        self.remind = QCheckBox(tr("sport_remind_auto"))
        self.remind.setChecked(old.remind)
        layout.addWidget(self.remind)
        self.record = QCheckBox(tr("sport_record_auto"))
        self.record.setChecked(old.record and not kids)
        self.extra = QSpinBox()
        self.extra.setRange(0, 120)
        self.extra.setValue(old.extra)
        self.extra.setAccessibleName(tr("sport_extra"))
        self.extend = QCheckBox(tr("sport_extend"))
        self.extend.setChecked(old.extend)
        if not kids:
            layout.addWidget(self.record)
            form = QFormLayout()
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.addRow(tr("sport_extra"), self.extra)
            layout.addLayout(form)
            layout.addWidget(_label("sport_extra_hint"))
            layout.addWidget(self.extend)
        if index >= 0:
            layout.addWidget(_label("sport_manage_hint"))
        self.hint = _label("sport_duplicate")
        self.hint.setText(tr("sport_duplicate", limit=watch.MAX_TERM, count=watch.MAX_WATCHES))
        layout.addWidget(self.hint)
        buttons = QDialogButtonBox()
        buttons.addButton(tr("common_cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        self.save = buttons.addButton(tr("common_save"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.save.setObjectName("Primary")
        if index >= 0:
            remove = buttons.addButton(tr("btn_remove"), QDialogButtonBox.ButtonRole.DestructiveRole)
            remove.clicked.connect(self._remove)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.term.textChanged.connect(self._update)
        self.kind.currentIndexChanged.connect(self._update)
        self.record.toggled.connect(self._update)
        self._update()
        self.resize(490, self.sizeHint().height())
        self.term.setFocus()
        self.term.selectAll()

    def _remove(self) -> None:
        self.result_prefs = replace(self.prefs, watches=tuple(
            w for i, w in enumerate(self.prefs.watches) if i != self.index))
        super().accept()

    def _draft(self) -> watch.Preferences:
        record = not self.kids and self.record.isChecked()
        new = watch.Watch(self.term.text().strip(), kind=self.kind.currentData(),
                          remind=self.remind.isChecked(), record=record,
                          extra=self.extra.value() if record else 0,
                          extend=record and self.extend.isChecked())
        rows = list(self.prefs.watches)
        if self.index >= 0:
            rows[self.index] = new
        else:
            rows.append(new)
        return replace(self.prefs, watches=tuple(rows))

    def _update(self) -> None:
        ok = watch.valid(self._draft())
        self.save.setEnabled(ok)
        self.hint.setVisible(not ok)
        self.extra.setEnabled(self.record.isChecked())
        self.extend.setEnabled(self.record.isChecked())

    def accept(self) -> None:
        self.result_prefs = self._draft()
        if watch.valid(self.result_prefs):
            super().accept()


class SportControls(QWidget):
    """A search of the visible guide and a filter for saved interests."""

    changed = pyqtSignal()
    pending = pyqtSignal()

    def __init__(self, grid):
        super().__init__(grid)
        self.grid = grid
        self.prefs = watch.Preferences()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.changed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.search = QLineEdit(placeholderText=tr("sport_find"))
        self.search.setObjectName("Search")
        self.search.setMaxLength(watch.MAX_TERM)
        self.search.setAccessibleName(tr("sport_find"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._typed)
        self.search.returnPressed.connect(self._submit)
        row.addWidget(self.search, 1)
        self.filters = QComboBox()
        self.filters.setAccessibleName(tr("sport_following"))
        self.filters.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.filters.setMinimumContentsLength(8)
        self.filters.currentIndexChanged.connect(self._submit)
        row.addWidget(self.filters)
        self.follow = QPushButton("+", objectName="InlineToggle")
        self.follow.setFixedWidth(32)
        self.follow.setToolTip(tr("sport_follow"))
        self.follow.setAccessibleName(tr("sport_follow"))
        self.follow.clicked.connect(self.add)
        row.addWidget(self.follow)
        self.options = QPushButton("…", objectName="InlineToggle")
        self.options.setToolTip(tr("sport_options"))
        self.options.setAccessibleName(tr("sport_options"))
        self.menu = QMenu(self.options)
        self.options.setMenu(self.menu)
        self.menu.aboutToShow.connect(self._menu)
        row.addWidget(self.options)
        self.reload()

    @staticmethod
    def can_save() -> bool:
        return not privacy.withheld() and not privacy.keeping_nothing()

    def reload(self) -> None:
        prefs = watch.load(self.grid.window.settings)
        self.follow.setEnabled(self.can_save() and len(prefs.watches) < watch.MAX_WATCHES)
        if prefs == self.prefs and self.filters.count():
            return
        self.prefs = prefs
        before = self.filters.currentData()
        with QSignalBlocker(self.filters):
            self.filters.clear()
            self.filters.addItem(tr("sport_watch_all"), "")
            if prefs.watches:
                self.filters.addItem(tr("sport_following"), "*")
            for item in prefs.watches:
                self.filters.addItem(item.term, item.term)
            self.filters.setCurrentIndex(max(0, self.filters.findData(before)))

    def watches(self) -> tuple[watch.Watch, ...]:
        pick = self.filters.currentData()
        return tuple(w for w in self.prefs.watches if pick in ("*", w.term))

    def _typed(self) -> None:
        self.pending.emit()
        self.debounce()

    def debounce(self) -> None:
        self._timer.start(220)

    def _submit(self) -> None:
        self._timer.stop()
        self.changed.emit()

    def _menu(self) -> None:
        self.menu.clear()
        if not self.can_save():
            self.menu.addAction(tr("demo_title") if privacy.keeping_nothing()
                                else tr("private_menu")).setEnabled(False)
            self.menu.addAction(tr("sport_back"), self.grid.sport_btn.click)
            return
        act = self.menu.addAction(tr("sport_spoilers"))
        act.setCheckable(True)
        act.setChecked(self.prefs.spoilers)
        act.setToolTip(tr("sport_spoilers_hint"))
        self.menu.setToolTipsVisible(True)
        act.triggered.connect(self._spoilers)
        self.menu.addSeparator()
        self.menu.addAction(tr("sport_follow"), self.add).setEnabled(self.follow.isEnabled())
        for i, item in enumerate(self.prefs.watches):
            tag = tr("sport_team") if item.kind == "team" else tr("sport_league")
            label = f"{tag} · {item.term}".replace("&", "&&")
            self.menu.addAction(label, lambda _checked=False, idx=i: self.edit(idx))
        self.menu.addSeparator()
        self.menu.addAction(tr("sport_back"), self.grid.sport_btn.click)

    def _spoilers(self, checked: bool) -> None:
        self._save(replace(self.prefs, spoilers=checked))

    def add(self) -> None:
        self.edit(-1)

    def edit(self, index: int, title: str = "") -> None:
        if not self.grid._sport_own() or not self.can_save():
            return
        grid = self.grid
        kids = getattr(grid.window, "_profile_kids", lambda: False)()
        dialog = WatchEditor(self, self.prefs, self.search.text().strip() or title, index, kids)
        try:
            if dialog.exec() and self.grid._sport_own():
                self._save(dialog.result_prefs)
        finally:
            dialog.deleteLater()

    def _save(self, prefs: watch.Preferences) -> None:
        w = self.grid.window
        if not self.grid._sport_own() or not self.can_save() or prefs == self.prefs:
            return
        if watch.load(w.settings) != self.prefs or not watch.save(w.settings, prefs):
            message_box.warning(self, tr("sport_manage"), tr("sport_watch_failed"))
        else:
            getattr(w, "_sport_watch_changed", lambda: None)()
        self.reload()
        self._submit()
