"""Settings, Sync: "Your devices" - the devices that sync with each other
(core/sync_devices.py), this computer first, then the one seen last first.

A row each: its name, or what it is when it has none, and under it what it
is and when it last synced - "Recently" for up to two days, since the time
can be a day old, then the date. This computer's can be given a name;
another can be taken off the list, asked first: that shuts nobody out, and
the question says so. The names are other devices' words: plain text, cleaned
as they are read. Drawn again only when something in it changed, so a button
under the keyboard stays where it is.
"""
from __future__ import annotations

from collections.abc import Callable

from PyQt6 import sip
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from ..core import sync, sync_devices
from ..i18n import tr
from . import message_box
from .home_devices import ROW_PAD
from .widgets import parts_line

_KINDS = {"phone": "srv_phone", "tablet": "srv_tablet", "tv": "nav_tv",
          "computer": "castrx_default_name", "server": "hs_title"}


def kind_words(dev: sync_devices.Device) -> str:
    return tr(_KINDS.get(dev.kind, "sync_dev_unknown"))


def shown_name(dev: sync_devices.Device) -> str:
    return dev.name or kind_words(dev)


def facts(dev: sync_devices.Device) -> str:
    """The line under a device's name."""
    from .qt_i18n import format_when
    when = (tr("set_card_this_computer") if dev.own else
            tr("sync_dev_recent") if dev.days is None else format_when(dev.seen, "d MMM yyyy"))
    return parts_line([kind_words(dev) if dev.name else "", when])


def _plain(text: str, name: str) -> QLabel:
    # A name in Latin letters begins where the row does, right to left too.
    label = QLabel(f"\u200f{text}" if QApplication.isRightToLeft() else text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setObjectName(name)
    return label


class DeviceList(QWidget):
    """The rows. *devices* says what to show, *rename* (the new name) and
    *take_off* (a device's id) are the window's."""

    #: Read again, whether or not a row changed.
    drawn = pyqtSignal()

    def __init__(self, devices: Callable[[], list[sync_devices.Device]],
                 rename: Callable[[str], None], take_off: Callable[[str], None],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._devices, self._rename, self._take_off = devices, rename, take_off
        self._key: tuple = ()
        #: The button on each row, by the device's id.
        self.buttons: dict[str, QPushButton] = {}
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)

    def refresh(self) -> None:
        if sip.isdeleted(self):
            return
        self._draw()
        self.drawn.emit()

    def _draw(self) -> None:
        devs = self._devices()
        key = tuple((d.ident, shown_name(d), facts(d)) for d in devs)
        if key == self._key:
            return
        self._key = key
        held = next((i for i, b in self.buttons.items()
                     if not sip.isdeleted(b) and b.hasFocus()), None)
        self.buttons = {}
        while self.lay.count():
            w = self.lay.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        for i, dev in enumerate(devs):
            if i:
                line = QFrame()
                line.setObjectName("SettingsRowLine")
                line.setFixedHeight(1)
                self.lay.addWidget(line)
            self.lay.addWidget(self._row(dev))
        if held is not None and self.buttons:
            # The keyboard stays in the list when the row it was on goes.
            self.buttons.get(held, next(iter(self.buttons.values()))).setFocus()

    def _row(self, dev: sync_devices.Device) -> QWidget:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, ROW_PAD, 0, ROW_PAD)
        h.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(_plain(shown_name(dev), "SettingsLabel"))
        line = _plain(facts(dev), "SettingsHint")
        line.setStyleSheet("font-size:12px;")
        text.addWidget(line)
        h.addLayout(text, 1)
        if dev.own:
            btn = QPushButton(tr("ctx_rename"))
            btn.setAccessibleName(tr("sync_dev_name_title"))
            btn.clicked.connect(self.ask_name)
        else:
            btn = QPushButton(tr("hs_dev_remove"))
            btn.setAccessibleName(tr("hs_dev_remove_name", name=shown_name(dev)))
            btn.clicked.connect(lambda _c=False, d=dev: self.ask_take_off(d))
        self.buttons[dev.ident] = btn
        h.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def ask_name(self, _checked: bool = False) -> None:
        own = next((d for d in self._devices() if d.own), None)
        plain = sync_devices.SYSTEM_NAMES.get(sync.system_of(), "") or tr("castrx_default_name")
        name = own.name if own is not None and own.name != plain else ""
        got, ok = message_box.get_text(
            self.window(), tr("sync_dev_name_title"), tr("sync_dev_name_ask", name=plain), name,
            placeholder=plain, max_length=sync_devices.NAME_MAX)
        if ok:
            self._rename(got)
            self.refresh()

    def ask_take_off(self, dev: sync_devices.Device) -> None:
        name = shown_name(dev)
        if message_box.confirm(self.window(), tr("hs_dev_remove_name", name=name),
                               tr("sync_dev_remove_q", name=name), default_yes=False,
                               yes=tr("btn_remove"), no=tr("common_cancel")):
            self._take_off(dev.ident)
            self.refresh()
