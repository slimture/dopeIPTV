"""WireGuard's devices (Settings > Home server, under Reach from away;
docs/design/remote-access.md, section 8): the phones and computers let into
the tunnel, each taken out alone, and a new one added - its configuration
shown once as a QR code the WireGuard app scans, or saved as a file for a
computer, and never kept. The window's server does the work
(services/server_api.py ``wg_state``, ``wg_add``, ``wg_remove``), adding
and taking out off the window's thread."""

from __future__ import annotations

import os
import re
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QDateTime, QLocale, Qt, QTimer
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
)

from ..core.workers import run_async
from ..i18n import tr
from . import file_pick, message_box
from .phone_remote import QrView, fit_height
from .theme import P

#: How often the list looks at the devices' last handshakes.
LOOK_MS = 2000
#: A device's name as asked for (core/wireguard.clean_name keeps less).
NAME_MAX = 40
_PUBLIC = Qt.ItemDataRole.UserRole
_NAME = Qt.ItemDataRole.UserRole + 1


def seen_text(handshake: int, now: int | None = None) -> str:
    """When a device last reached the server: connected now, a time today,
    else a date."""
    from ..core import wireguard as wg
    if handshake <= 0:
        return tr("srv_wg_never")
    if wg.connected(int(handshake), now):
        return tr("srv_wg_connected")
    at = QDateTime.fromSecsSinceEpoch(int(handshake))
    today = QDateTime.fromSecsSinceEpoch(int(now)) if now else QDateTime.currentDateTime()
    loc = QLocale()
    when = (loc.toString(at.time(), QLocale.FormatType.ShortFormat)
            if at.date() == today.date()
            else loc.toString(at.date(), QLocale.FormatType.ShortFormat))
    return tr("srv_wg_seen", when=when)


def file_name(name: str) -> str:
    """The file a device's configuration is saved as: the tunnel's name in
    the WireGuard apps, which take letters, digits, "-", "_" and "=" and at
    most 15 of them (an interface's name on Linux)."""
    word = re.sub(r"[^A-Za-z0-9_=-]+", "-", name).strip("-")[:15].strip("-")
    return f"{word or 'dopeiptv'}.conf"


def _plain(label: QLabel, size: int, colour: str, bold: bool = False) -> QLabel:
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setStyleSheet(f"font-size:{size}px; color:{colour};"
                        + (" font-weight:700;" if bold else ""))
    return label


class WgCodeDialog(QDialog):
    """A new device's configuration, shown once: the QR code the WireGuard
    app scans, or Save as file for a computer. Closed, it is forgotten."""

    WIDTH = 420

    def __init__(self, parent: Any, name: str, text: str) -> None:
        super().__init__(parent)
        self._text = text
        self._name = name
        title = tr("srv_wg_code_title", name=name)
        self.setWindowTitle(title)
        self.setMinimumWidth(self.WIDTH)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 22, 24, 20)
        col.setSpacing(10)
        col.addWidget(_plain(QLabel(title), 16, P["text"], bold=True))
        col.addWidget(_plain(QLabel(tr("srv_wg_code_text")), 13, P["text2"]))
        self.code = QrView(self, side=300)
        self.code.set_text(text, name=tr("srv_wg_code_name", name=name))
        col.addWidget(self.code, 0, Qt.AlignmentFlag.AlignHCenter)
        self.said = _plain(QLabel(""), 12, P["muted"])
        self.said.setVisible(False)
        col.addWidget(self.said)
        buttons = QHBoxLayout()
        self.save_btn = QPushButton(tr("srv_wg_save"))
        self.save_btn.clicked.connect(self._save)
        close = QPushButton(tr("common_close"), objectName="Primary")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        buttons.addWidget(self.save_btn)
        buttons.addStretch(1)
        buttons.addWidget(close)
        col.addLayout(buttons)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt hook
        super().showEvent(event)
        fit_height(self)

    def _say(self, words: str) -> None:
        self.said.setText(words)
        self.said.setVisible(bool(words))
        fit_height(self)

    def _save(self) -> None:
        path = file_pick.save_file(self, tr("srv_wg_save"), file_name(self._name),
                                   "WireGuard (*.conf)")
        if not path or not self._text:
            return
        if not path.lower().endswith(".conf"):
            path += ".conf"
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(self._text)
            try:
                os.chmod(path, 0o600)       # one that was there kept its own mode
            except OSError:
                pass
        except OSError:
            self._say(tr("srv_wg_save_failed"))
            return
        self._say(tr("srv_wg_saved"))

    def done(self, result: int) -> None:
        self._text = ""
        self.code.set_text("", name="")
        super().done(result)


class WgDevicesDialog(QDialog):
    """The devices let into WireGuard: when each last reached the server,
    Add a device… and Remove. *api_of*: the window's running server API,
    None while there is none; *pool* the window's, for the work."""

    WIDTH = 480

    def __init__(self, parent: Any, api_of: Callable[[], Any], pool: Any) -> None:
        super().__init__(parent)
        self._pool = pool
        self._api_of = api_of
        self._busy = False
        self.setWindowTitle(tr("srv_wg_devices"))
        self.setMinimumWidth(self.WIDTH)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 22, 24, 20)
        col.setSpacing(10)
        col.addWidget(_plain(QLabel(tr("srv_wg_devices")), 16, P["text"], bold=True))
        self.state = _plain(QLabel(""), 13, P["text2"])
        col.addWidget(self.state)
        # Where a player on these devices finds the server (3675 inside).
        self.inside = _plain(QLabel(""), 13, P["text2"])
        self.inside.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.inside.setVisible(False)
        col.addWidget(self.inside)
        self.list = QListWidget()
        self.list.setAccessibleName(tr("srv_wg_devices"))
        self.list.itemSelectionChanged.connect(self._sync)
        col.addWidget(self.list, 1)
        buttons = QHBoxLayout()
        self.add_btn = QPushButton(tr("srv_wg_add"), objectName="Primary")
        self.add_btn.clicked.connect(self._add)
        self.remove_btn = QPushButton(tr("srv_wg_remove"))
        self.remove_btn.clicked.connect(self._remove)
        close = QPushButton(tr("common_close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.remove_btn)
        buttons.addStretch(1)
        buttons.addWidget(close)
        col.addLayout(buttons)
        self._look = QTimer(self)
        self._look.setInterval(LOOK_MS)
        self._look.timeout.connect(self.refresh)
        self._look.start()
        self.refresh()

    def _api(self) -> Any:
        try:
            return self._api_of()
        except Exception:  # noqa: BLE001 - a window without its server
            return None

    def _state(self) -> dict[str, Any] | None:
        api = self._api()
        if api is None:
            return None
        try:
            return api.wg_state()
        except Exception:  # noqa: BLE001 - said as not running
            return None

    def _picked(self) -> QListWidgetItem | None:
        got = self.list.selectedItems()
        return got[0] if got else None

    def refresh(self) -> None:
        if sip.isdeleted(self.list):
            return
        st = self._state()
        running = bool(st and st.get("running"))
        devices = [d for d in (st or {}).get("devices") or [] if isinstance(d, dict)]
        rows = [(str(d.get("public", "")), str(d.get("name", "")),
                 f"{d.get('name', '')}  ·  {seen_text(int(d.get('handshake') or 0))}")
                for d in devices]
        have = [self.list.item(i).data(_PUBLIC) for i in range(self.list.count())]
        if have == [r[0] for r in rows]:
            for i, (_pub, _name, text) in enumerate(rows):
                item = self.list.item(i)
                if item.text() != text:
                    item.setText(text)
        else:
            picked = self._picked()
            keep = picked.data(_PUBLIC) if picked is not None else None
            self.list.blockSignals(True)
            self.list.clear()
            for public, name, text in rows:
                item = QListWidgetItem(text)
                item.setData(_PUBLIC, public)
                item.setData(_NAME, name)
                self.list.addItem(item)
                if public == keep:
                    item.setSelected(True)
                    self.list.setCurrentItem(item)
            self.list.blockSignals(False)
        words = (tr("srv_wg_not_running", server=tr("nerd_server"), away=tr("srv_away"))
                 if not running else ("" if rows else tr("srv_wg_none")))
        if self.state.text() != words:
            self.state.setText(words)
        self.state.setVisible(bool(words))
        port = int((st or {}).get("home_port") or 0)
        where = str((st or {}).get("server_ip") or "")
        inside = (tr("srv_wg_inside", address=f"http://{where}:{port}")
                  if running and port and where else "")
        if self.inside.text() != inside:
            self.inside.setText(inside)
        self.inside.setVisible(bool(inside))
        self.list.setVisible(bool(rows))
        self.add_btn.setEnabled(running and not self._busy)
        self._sync()

    def _sync(self) -> None:
        self.remove_btn.setEnabled(self._picked() is not None and not self._busy)

    def _hold(self, busy: bool) -> None:
        self._busy = busy
        self.refresh()

    # -- adding ----------------------------------------------------------------------------
    def _add(self) -> None:
        st = self._state()
        if not st or not st.get("running"):
            self.refresh()
            return
        if not st.get("endpoint"):
            message_box.warning(self, tr("srv_wg_add"), tr("srv_wg_need_address"))
            return
        name, ok = message_box.get_text(self, tr("srv_wg_add"), tr("srv_wg_name_ask"),
                                        max_length=NAME_MAX)
        name = " ".join(name.split())
        if not ok or not name:
            return
        api = self._api()
        if api is None:
            return
        self._hold(True)
        run_async(self._pool, api.wg_add, lambda got: self._added(name, got),
                  lambda _msg: self._add_failed(), name)

    def _added(self, name: str, got: Any) -> None:
        if sip.isdeleted(self):
            return
        self._hold(False)
        text = got[0] if isinstance(got, tuple) and got else ""
        if not text:
            self._add_failed()
            return
        code = WgCodeDialog(self, name, text)
        del text, got
        code.exec()
        code.deleteLater()

    def _add_failed(self) -> None:
        if sip.isdeleted(self):
            return
        self._hold(False)
        message_box.warning(self, tr("srv_wg_add"), tr("srv_wg_add_failed"))

    # -- taking out -------------------------------------------------------------------------
    def _remove(self) -> None:
        item = self._picked()
        api = self._api()
        if item is None or api is None:
            return
        name = str(item.data(_NAME) or "")
        if not message_box.confirm(self, tr("srv_wg_remove"),
                                   tr("srv_wg_remove_ask", name=name),
                                   default_yes=False, danger=True):
            return
        self._hold(True)
        run_async(self._pool, api.wg_remove, lambda _got: self._hold(False),
                  lambda _msg: self._hold(False), str(item.data(_PUBLIC)))

    def done(self, result: int) -> None:
        self._look.stop()
        super().done(result)
