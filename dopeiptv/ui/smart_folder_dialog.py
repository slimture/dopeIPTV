"""A filter for the current list, optionally saved as a smart folder."""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIntValidator
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..core import smart_folders as sf
from ..i18n import tr
from . import a11y, message_box
from .theme import P


def _label(text: str) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


class SmartFolderDialog(QDialog):
    def __init__(self, parent, scope: str, title: str, mode: str, rules: list[sf.Rule],
                 active: sf.Rule | None):
        super().__init__(parent)
        self.setWindowTitle(tr("smart_title"))
        self.scope = scope
        self.original: sf.Rule | None = None
        self.rule: sf.Rule | None = None
        self.write = False
        layout = QVBoxLayout(self)
        layout.addWidget(_label(tr("smart_scope", name=title)))
        selection = QHBoxLayout()
        self.folders = QComboBox()
        self.folders.setAccessibleName(tr("smart_title"))
        self.folders.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.folders.addItem(tr("smart_new"), None)
        for rule in rules:
            if rule.scope == scope:
                self.folders.addItem(rule.name, rule)
                if rule == active:
                    self.folders.setCurrentIndex(self.folders.count() - 1)
        selection.addWidget(self.folders, 1)
        self.remove = QPushButton(tr("btn_remove"))
        self.remove.clicked.connect(self._remove)
        selection.addWidget(self.remove)
        layout.addLayout(selection)
        layout.addWidget(_label(tr("smart_hint")))
        scroll = a11y.unfocused(QScrollArea())
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        form = QFormLayout(body)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setContentsMargins(0, 0, 0, 0)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        def field(key: str, widget):
            widget.setAccessibleName(tr(key))
            form.addRow(tr(key), widget)
            return widget

        def edit(key: str, digits: int = 0):
            line = QLineEdit()
            line.setClearButtonEnabled(True)
            line.setMaxLength(digits or sf.MAX_TEXT)
            if digits:
                line.setValidator(QIntValidator(1, 10 ** digits - 1, line))
            return field(key, line)

        self.genre = edit("smart_genre")
        self.first = edit("smart_year_from", 4)
        self.last = edit("smart_year_to", 4)
        self.rating = field("smart_rating", QDoubleSpinBox())
        self.rating.setDecimals(1)
        self.rating.setRange(0, 10)
        self.rating.setSingleStep(.5)
        self.rating.setSpecialValueText(tr("cat_all"))
        self.minutes = edit("smart_minutes" if mode == "vod" else "smart_episode", 3)
        self.language = edit("smart_language")
        self.status = field("smart_status", QComboBox())
        for key, word in zip(sf.STATUSES, ("cat_all", "rec_unwatched", "smart_started",
                                             "nav_watched"), strict=True):
            self.status.addItem(tr(word), key)
        self.name = edit("smart_name")
        self.error = _label(tr("smart_invalid"))
        self.error.setStyleSheet(f"color:{P['error']}")
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox()
        role = QDialogButtonBox.ButtonRole
        if active:
            buttons.addButton(tr("smart_clear"), role.ResetRole).clicked.connect(self.accept)
        buttons.addButton(tr("common_cancel"), role.RejectRole).clicked.connect(self.reject)
        self.save = buttons.addButton(tr("smart_save"), role.ActionRole)
        self.save.clicked.connect(lambda: self._apply(True))
        apply = buttons.addButton(tr("common_apply"), role.AcceptRole)
        apply.setObjectName("Primary")
        apply.clicked.connect(lambda: self._apply(False))
        layout.addWidget(buttons)
        self.name.textChanged.connect(lambda text: self.save.setEnabled(bool(text.strip())))
        self.folders.currentIndexChanged.connect(self._load)
        self._load()
        if active and not active.name:
            self._fill(active)
        self.resize(530, min(520, self.screen().availableGeometry().height() - 50))

    def _load(self) -> None:
        self.original = self.folders.currentData()
        self.remove.setEnabled(self.original is not None)
        self._fill(self.original or sf.Rule(self.scope))

    def _fill(self, row: sf.Rule) -> None:
        self.error.hide()
        self.name.setText(row.name)
        self.save.setEnabled(bool(row.name))
        self.genre.setText(row.genre)
        self.language.setText(row.language)
        self.first.setText(str(row.first or ""))
        self.last.setText(str(row.last or ""))
        self.rating.setValue(row.rating)
        self.minutes.setText(str(row.minutes or ""))
        self.status.setCurrentIndex(self.status.findData(row.status))

    def _apply(self, save: bool) -> None:
        def number(line):
            value = line.text()
            return 0 if not value else int(value) if value.isdecimal() else -1

        rule = sf.Rule(self.scope, self.name.text().strip(), self.genre.text().strip(),
                       self.language.text().strip(), number(self.first), number(self.last),
                       self.rating.value(), number(self.minutes), self.status.currentData())
        if not rule.valid(saved=save):
            self.error.show()
            return
        self.write = save
        self.rule = rule if save or rule == self.original else replace(rule, name="")
        self.accept()

    def _remove(self) -> None:
        if self.original and message_box.confirm(
                self, tr("smart_title"), tr("smart_remove", name=self.original.name),
                default_yes=False):
            self.write = True
            self.accept()
