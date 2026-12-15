"""A DVB tuner of this computer's own in the add-a-source forms and on a
source's page (core/dvb_tuner.py does the work): which tuner, what it
receives, the region's scan file the system ships - or one picked -, and on
a source's page whether to search for its channels again. Without the
system's dvbv5 tools it says which package has them, and offers nothing
more."""

from __future__ import annotations

import os
import secrets
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QLabel, QWidget

from ..core import connections, dvb_tuner
from ..i18n import tr
from ..providers.dvb import SCAN_ID_KEY, SCAN_KEY, SYSTEM_KEY, family_of
from . import file_pick
from .theme import P

#: The region list's last entry: a scan file picked from the disk.
OTHER = "\0other"
#: A source's name when none is typed, by reception.
NAMES = {"t": "DVB-T", "c": "DVB-C", "s": "DVB-S"}


def offered(kind: str = "") -> bool:
    """Whether the kind is offered: a tuner here - or a source of it edited."""
    return kind == "dvb" or dvb_tuner.offered()


class DvbFields(QWidget):
    def __init__(self, options: dict | None = None, server: str = "",
                 editing: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        opts = dict(options or {})
        self._kept = (str(opts.get(SYSTEM_KEY) or ""), str(opts.get(SCAN_KEY) or ""),
                      str(opts.get(SCAN_ID_KEY) or ""))
        # One new scan per form, however often it is stored meanwhile.
        self._new_id = secrets.token_hex(4)
        self._scan = self._kept[1]
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        self.note = QLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.tuner = QComboBox()
        for a, f in dvb_tuner.tuners():
            self.tuner.addItem(f"adapter{a}/frontend{f}", dvb_tuner.server_of(a, f))
        w = dvb_tuner.where(server)
        if w is not None:
            mine = dvb_tuner.server_of(w.adapter, w.frontend)
            if self.tuner.findData(mine) < 0:
                self.tuner.addItem(f"adapter{w.adapter}/frontend{w.frontend}", mine)
            self.tuner.setCurrentIndex(self.tuner.findData(mine))
        self.system = QComboBox()
        for fam in dvb_tuner.FAMILIES:
            self.system.addItem("", fam)
        self.system.setCurrentIndex(max(0, self.system.findData(family_of(opts))))
        self.region = QComboBox()
        self.region.setMinimumContentsLength(16)
        self.region.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.rescan = QCheckBox()
        self._labels = [QLabel() for _i in range(3)]
        form.addRow(self.note)
        for label, field in zip(self._labels, (self.tuner, self.system, self.region), strict=True):
            form.addRow(label, field)
        form.addRow("", self.rescan)
        if not editing:
            form.setRowVisible(self.rescan, False)
        self._missing = bool(dvb_tuner.missing_tools())
        if self._missing:
            for field in (self.tuner, self.system, self.region, self.rescan):
                form.setRowVisible(field, False)
        self.retranslate()
        self.system.currentIndexChanged.connect(self._fill_regions)
        self.region.activated.connect(self._region_picked)

    def retranslate(self) -> None:
        self.note.setText(tr("dvb_tools_missing" if self._missing else "dvb_hint"))
        self.note.setStyleSheet(
            f"color:{P['warn'] if self._missing else P['muted2']}; font-size:12px;")
        for label, key, field in zip(self._labels, ("dvb_tuner", "dvb_reception", "dvb_region"),
                                     (self.tuner, self.system, self.region), strict=True):
            label.setText(tr(key))
            field.setAccessibleName(tr(key))
        for i in range(self.system.count()):
            self.system.setItemText(i, tr(dvb_tuner.LABELS[self.system.itemData(i)]))
        self.rescan.setText(tr("dvb_rescan"))
        self._fill_regions()

    def _fill_regions(self, *_a: Any) -> None:
        files = dvb_tuner.scan_files(self.family())
        if self._scan and self._scan not in files and self.family() == self._kept[0]:
            files.append(self._scan)
        self.region.blockSignals(True)
        try:
            self.region.clear()
            for path in files:
                self.region.addItem(os.path.basename(path), path)
            self.region.addItem(tr("dvb_region_other"), OTHER)
            idx = self.region.findData(self._scan)
            self.region.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.region.blockSignals(False)
        self._scan = self._chosen()

    def _chosen(self) -> str:
        data = self.region.currentData()
        return str(data) if data and data != OTHER else ""

    def _region_picked(self, _index: int) -> None:
        if self.region.currentData() != OTHER:
            self._scan = self._chosen()
            return
        path = file_pick.open_file(self, tr("dvb_region_pick"))
        if path:
            self.region.insertItem(self.region.count() - 1, os.path.basename(path), path)
            self._scan = path
        idx = self.region.findData(self._scan)
        self.region.setCurrentIndex(idx if idx >= 0 else self.region.count() - 1)

    # -- what it says ----------------------------------------------------------------

    def family(self) -> str:
        return str(self.system.currentData() or "t")

    def server(self) -> str:
        return str(self.tuner.currentData() or "")

    def scan_file(self) -> str:
        return self._scan

    def default_name(self) -> str:
        return NAMES.get(self.family(), "DVB")

    def problem(self) -> str | None:
        """Why it cannot be kept as it is (an i18n key), or None."""
        if self._missing:
            return "dvb_tools_missing"
        if not self.server():
            return "err_dvb_gone"
        return None if self._scan else "dvb_region_needed"

    def options(self, options: dict) -> dict:
        """*options* with the tuner's own: reception, region, the scan they
        were found by - a new one when either changed or Search again is
        ticked - and its one connection at a time."""
        out = dict(options)
        family, scan = self.family(), self._scan
        same = (family, scan) == self._kept[:2] and self._kept[2] and not self.rescan.isChecked()
        out.update({SYSTEM_KEY: family, SCAN_KEY: scan,
                    SCAN_ID_KEY: self._kept[2] if same else self._new_id,
                    connections.OWN_KEY: "1"})
        return out
