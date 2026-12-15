"""Add a network share - Local files' "+ Add a network share…" (the
category column's row and the calm word where there is no folder yet) and
Settings > Local files: the shares this computer has mounted that are not
among Local files' folders yet, each added with one click, and under them
how to mount one on this system - GNOME Files' Other Locations (Smb4K on
KDE), Finder's Connect to Server, File Explorer's Map network drive - this
system's alone.

dopeIPTV speaks no SMB, NFS, AFP or WebDAV of its own and asks for no
password: the system mounts a share with its own sign-in, and Local files
reads the folder it is then (core/net_shares.py). What is mounted is read
on the pool, never on the window's thread - a share that does not answer
could hold it -, and again with Look again; a late answer, or one for a
window already closed, is let go. A share's name is the server's words:
plain text, with places to break a long path."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from itertools import pairwise
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
    QWidget,
)

from ..core import net_shares
from ..core.net_shares import Share
from ..core.workers import run_async
from ..i18n import tr
from . import a11y
from .message_box import breakable
from .phone_remote import fit_height
from .theme import P
from .widgets import parts_line


def _label(text: str, size: int, colour: str, bold: bool = False) -> QLabel:
    label = QLabel(breakable(text))
    # A server's, a share's or a path's words are words.
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setAccessibleName(text)
    label.setStyleSheet(f"font-size:{size}px; color:{colour}; background:transparent;"
                        + (" font-weight:700;" if bold else ""))
    return label


class ShareRow(QWidget):
    """One share: its name, its kind and where it is mounted, and Add."""

    def __init__(self, share: Share, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.share = share
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.name = _label(share.name, 13, P["text"], bold=True)
        self.where = _label(parts_line([share.kind_words, share.path]), 12, P["muted"])
        words.addWidget(self.name)
        words.addWidget(self.where)
        row.addLayout(words, 1)
        self.add = QPushButton(tr("share_add"))
        self.add.setObjectName("ShareAdd")
        self.add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add.setAccessibleName(tr("share_add_a11y", name=share.name))
        row.addWidget(self.add, 0, Qt.AlignmentFlag.AlignVCenter)

    def mark_added(self) -> None:
        self.add.setText(tr("share_added"))
        self.add.setAccessibleName(tr("share_added_a11y", name=self.share.name))
        self.add.setEnabled(False)


class NetShareDialog(QDialog):
    """The window. *added* gives Local files' folders as they are now;
    *add* adds one (False: it was one already); *pool* is the window's, for
    reading what is mounted; *look* what reads it (core/net_shares.mounted)
    and *platform* the system whose steps are shown - the tests' seams."""

    WIDTH = 540
    #: The most the list of shares takes before it scrolls.
    ROWS_MOST = 260

    def __init__(self, parent: Any, added: Callable[[], Sequence[str]],
                 add: Callable[[str], bool], pool: Any, *,
                 look: Callable[[], list[Share]] | None = None,
                 platform: str | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("NetShareDialog")
        self._added, self._add, self._pool = added, add, pool
        self._look = look or net_shares.mounted
        self._platform = platform
        self._gen = 0
        self.rows: list[ShareRow] = []
        #: The folders added from here, in order.
        self.taken: list[str] = []
        self.setWindowTitle(tr("share_title"))
        self.setAccessibleName(tr("share_title"))
        self.setMinimumWidth(self.WIDTH)
        self.setStyleSheet(f"QDialog#NetShareDialog {{ background:{P['bg']}; }}")
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 22, 24, 20)
        col.setSpacing(10)
        col.addWidget(_label(tr("share_title"), 17, P["text"], bold=True))
        self.intro = _label(tr("share_intro"), 13, P["text2"])
        col.addWidget(self.intro)
        col.addSpacing(4)
        col.addWidget(_label(tr("share_mounted"), 13, P["text"], bold=True))
        self.status = _label("", 12, P["muted"])
        col.addWidget(self.status)
        self.area = QScrollArea()
        self.area.setObjectName("ShareList")
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setStyleSheet("QScrollArea#ShareList, QScrollArea#ShareList > QWidget"
                                " > QWidget { background:transparent; }")
        # Its rows' Add buttons are the stops, not the area around them.
        a11y.unfocused(self.area)
        self.area.setAccessibleName(tr("share_mounted"))
        self._inner = QWidget()
        self._rows_box = QVBoxLayout(self._inner)
        self._rows_box.setContentsMargins(0, 0, 0, 0)
        self._rows_box.setSpacing(2)
        self._rows_box.addStretch(1)
        self.area.setWidget(self._inner)
        self.area.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.area.hide()
        col.addWidget(self.area)
        again = QHBoxLayout()
        again.addStretch(1)
        self.look_again = QPushButton(tr("share_look_again"))
        self.look_again.setObjectName("ShareLookAgain")
        self.look_again.clicked.connect(self.refresh)
        again.addWidget(self.look_again)
        col.addLayout(again)
        col.addSpacing(6)
        col.addWidget(_label(tr("share_how"), 13, P["text"], bold=True))
        self.steps = _label(tr(net_shares.steps_key(platform)), 13, P["text2"])
        self.steps.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.steps)
        col.addSpacing(10)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_btn = QPushButton(tr("common_close"), objectName="Primary")
        self.close_btn.setDefault(True)
        self.close_btn.clicked.connect(self.accept)
        buttons.addWidget(self.close_btn)
        col.addLayout(buttons)
        self.resize(self.WIDTH, self.height())
        self.refresh()

    # -- what is mounted -------------------------------------------------------------

    def refresh(self) -> None:
        """Read what is mounted (again), on the pool."""
        self._gen += 1
        self.status.setText(tr("share_looking"))
        self.status.setAccessibleName(tr("share_looking"))
        self.status.show()
        self.look_again.setEnabled(False)
        run_async(self._pool, self._look, partial(self._found, self._gen),
                  partial(self._failed, self._gen))

    def _found(self, gen: int, shares: Any) -> None:
        if sip.isdeleted(self) or gen != self._gen:
            return
        mounted = [s for s in (shares or []) if isinstance(s, Share)]
        self.show_shares(mounted)

    def _failed(self, gen: int, _error: Any = None) -> None:
        if sip.isdeleted(self) or gen != self._gen:
            return
        self.show_shares([])

    def show_shares(self, mounted: Sequence[Share]) -> None:
        """The shares mounted now, those Local files has already left out."""
        self.look_again.setEnabled(True)
        offered = net_shares.not_added(mounted, self._added(), self._platform)
        for row in self.rows:
            self._rows_box.removeWidget(row)
            row.deleteLater()
        self.rows = []
        for share in offered:
            row = ShareRow(share, self._inner)
            row.add.clicked.connect(partial(self._take, row))
            self._rows_box.insertWidget(self._rows_box.count() - 1, row)
            self.rows.append(row)
        words = "" if offered else tr("share_all_added" if mounted else "share_none")
        self.status.setText(words)
        self.status.setAccessibleName(words)
        self.status.setVisible(bool(words))
        self.area.setVisible(bool(offered))
        self._order_tabs()
        self._fit()

    def _take(self, row: ShareRow) -> None:
        """Add pressed: the share one of Local files' folders, at once."""
        path = row.share.path
        if self._add(path) or path in self._added():
            self.taken.append(path)
            row.mark_added()
            nxt = next((r.add for r in self.rows if r.add.isEnabled()), self.close_btn)
            nxt.setFocus(Qt.FocusReason.TabFocusReason)

    # -- how it stands ---------------------------------------------------------------

    def _order_tabs(self) -> None:
        chain: list[QWidget] = [r.add for r in self.rows]
        chain += [self.look_again, self.close_btn]
        for a, b in pairwise(chain):
            QWidget.setTabOrder(a, b)

    def _fit(self) -> None:
        """The list as tall as its rows up to ``ROWS_MOST``, the window as
        tall as what it shows."""
        if self.rows:
            width = max(self.WIDTH, self.width()) - 48
            lay = self._inner.layout()
            need = (lay.totalHeightForWidth(width) if lay is not None and lay.hasHeightForWidth()
                    else self._inner.sizeHint().height())
            self.area.setFixedHeight(max(40, min(self.ROWS_MOST, need)))
        self.setMinimumHeight(0)
        fit_height(self)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt hook
        super().showEvent(event)
        self._fit()
