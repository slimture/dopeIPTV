"""A DVB tuner of this computer's own as a source (core/dvb_tuner.py does
the work): its channels as rows, their addresses ``dvbtuner://`` ones only
the rewind buffer reads. The first login scans for channels with the
region's scan file - minutes, on the login's worker, stopped by
``stop_scan`` -, and later ones read what that scan kept; a list asked for
by the way (the search, failover, Every source, server mode) never scans.
One tuner plays one channel at a time: its limit is one connection. No
guide of its own yet (DVB's EIT): ``guide_note`` says to add an XMLTV one.
"""

from __future__ import annotations

import os
import threading
from typing import Any

from ..core import dvb_tuner
from ..i18n import LocalizedError, tr
from .boxes import BoxClient

SYSTEM_KEY = "dvb_system"
SCAN_KEY = "dvb_scan"
SCAN_ID_KEY = "dvb_scan_id"


def family_of(options: dict | None) -> str:
    family = str((options or {}).get(SYSTEM_KEY) or "t")
    return family if family in dvb_tuner.FAMILIES else "t"


class DvbClient(BoxClient):
    LOG_NAME = "DVB tuner"
    KIND = "DVB"
    max_connections = 1

    def __init__(self, server: str, username: str = "", password: str = "",
                 options: dict | None = None) -> None:
        super().__init__("", "", "", options)
        self.server = str(server or "").strip()
        # Never empty: server mode asks a box with none for its tuners.
        self.box_info = {"name": "DVB"}
        self._scanner = dvb_tuner.Scanner()
        self._by_the_way = threading.local()

    def stop_scan(self) -> None:
        """A scan under way ended (the first-run guide's Back)."""
        self._scanner.stop()

    def _ensure(self, refresh: bool = True) -> None:
        self._by_the_way.on = True
        try:
            super()._ensure(refresh)
        finally:
            self._by_the_way.on = False

    def _where(self) -> dvb_tuner.Where:
        w = dvb_tuner.where(self.server)
        if w is None:
            raise LocalizedError("err_dvb_gone")
        return w

    def _probe(self) -> dict:
        w = self._where()
        if not os.path.exists(w.device):
            raise LocalizedError("err_dvb_gone")
        if dvb_tuner.missing_tools():
            raise LocalizedError("dvb_tools_missing")
        return {"name": "DVB"}

    def _load(self) -> tuple[list[dict], list[dict]]:
        w = self._where()
        family = family_of(self.options)
        scan_file = str(self.opt(SCAN_KEY, ""))
        fid = dvb_tuner.family_id(w, family, scan_file, str(self.opt(SCAN_ID_KEY, "")))
        scanner = None if getattr(self._by_the_way, "on", False) else self._scanner
        try:
            found = dvb_tuner.channels(w, fid, family, scan_file, scanner)
        except dvb_tuner.TunerError as e:
            raise LocalizedError(e.key) from None
        except OSError as e:
            raise LocalizedError("err_dvb_scan_failed") from e
        self.guide_note = tr("dvb_no_guide")
        rows: list[dict[str, Any]] = []
        for ch in found:
            rows.append({"key": ch.key, "name": ch.name,
                         "category": tr("satip_radio") if ch.radio else tr("box_channels"),
                         "url": dvb_tuner.stream_url(self.server, fid, ch.key),
                         "num": ch.number or None})
        return rows, []
