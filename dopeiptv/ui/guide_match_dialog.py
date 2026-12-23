"""The guide channels suggested for a source's channels (core/guide_match.py)
in a window: each channel without programmes, the guide channel that looks
like its own and how sure that is - ticked when it is sure, for the person
to keep the ticked ones or all of them. It only shows and asks; the window
keeps what was chosen (ui/mw_box.py's ``_match_guide_channels``)."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from ..core import guide_match
from ..i18n import tr
from .theme import P
from .widgets import plain_text

#: Ticked from the start at this confidence or more.
TICKED_FROM = 70
HOW_WORDS = {guide_match.ID: "gm_by_id", guide_match.NAME: "gm_by_name",
             guide_match.LOOSE: "gm_by_similar", guide_match.LOGO: "gm_by_logo"}


def match_words(s: guide_match.Suggestion) -> str:
    return f"{s.confidence}% · {tr(HOW_WORDS.get(s.how, 'gm_by_similar'))}"


class GuideMatchDialog(QDialog):
    """The suggestions, a row each; ``chosen`` the ones to keep."""

    keep = pyqtSignal(list)

    def __init__(self, suggestions: list[guide_match.Suggestion], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("gm_title"))
        self.resize(760, 520)
        self.suggestions = list(suggestions)
        lay = QVBoxLayout(self)
        hint = QLabel(tr("gm_hint") if self.suggestions else tr("gm_none"))
        hint.setTextFormat(Qt.TextFormat.PlainText)
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{P['muted']};")
        lay.addWidget(hint)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels([tr("pal_kind_channel"), tr("gm_col_guide"), tr("gm_col_match")])
        self.tree.setAccessibleName(tr("gm_title"))
        self.tree.header().setAccessibleName(tr("gm_col_match"))
        for s in self.suggestions:
            item = QTreeWidgetItem([s.channel_name, f"{s.guide_name} ({s.guide_id})",
                                    match_words(s)])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if s.confidence >= TICKED_FROM
                               else Qt.CheckState.Unchecked)
            # Channel and guide names come from outside: shown as words, and
            # said whole where a column cuts them.
            item.setToolTip(0, plain_text(s.channel_name))
            item.setToolTip(1, plain_text(f"{s.guide_name} ({s.guide_id})"))
            self.tree.addTopLevelItem(item)
        for col, w in ((0, 260), (1, 300)):
            self.tree.setColumnWidth(col, w)
        lay.addWidget(self.tree, 1)
        self.tree.setVisible(bool(self.suggestions))      # in the window first
        row = QHBoxLayout()
        self.all_btn = QPushButton(tr("gm_keep_all"))
        self.all_btn.setAccessibleName(tr("gm_keep_all"))
        self.all_btn.clicked.connect(self._keep_all)
        row.addWidget(self.all_btn)
        row.addStretch(1)
        buttons = QDialogButtonBox()
        self.ok_btn = buttons.addButton(tr("gm_keep_ticked"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok_btn.setObjectName("Primary")
        self.ok_btn.setVisible(bool(self.suggestions))
        close = buttons.addButton(tr("common_close"), QDialogButtonBox.ButtonRole.RejectRole)
        close.setAutoDefault(not self.suggestions)
        buttons.accepted.connect(self._keep_ticked)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        lay.addLayout(row)
        self.all_btn.setVisible(bool(self.suggestions))

    def chosen(self) -> list[guide_match.Suggestion]:
        """The suggestions ticked."""
        out = []
        for i, s in enumerate(self.suggestions):
            item = self.tree.topLevelItem(i)
            if item is not None and item.checkState(0) == Qt.CheckState.Checked:
                out.append(s)
        return out

    def _keep_ticked(self) -> None:
        self.keep.emit(self.chosen())
        self.accept()

    def _keep_all(self) -> None:
        self.keep.emit(list(self.suggestions))
        self.accept()
