"""WireGuard's rows on Settings > Home server (ui/set_home_run.py;
docs/design/remote-access.md, section 8): the switch - asked first, this
computer's alone, never synced or in a backup -, what it runs as, the
server's own name a device is told, and the way to its devices
(ui/wg_devices.py). Shown only where ``dopeiptv-wg`` is part of the build,
while server mode is on - Reach from away is another way, not needed for
this one (8 December 2026); the name under the page's Advanced where it
has one (``rows``' *advanced*). The guide for a phone away
(ui/away_guide.py) turns it on too: ``follow`` shows what is stored."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QLineEdit, QPushButton

from ..i18n import tr
from .settings_ui import ToggleSwitch

if TYPE_CHECKING:
    from .mw_settings import SettingsContext

#: How often the state line looks at the running server.
LOOK_MS = 2000


def state_text(st: dict[str, Any] | None) -> str:
    """What WireGuard runs as, in a line: on with its port and what a device
    is told, on without an address known, a port another program holds,
    could not start, or starting."""
    from ..core import wireguard as wg
    if not st:
        return tr("srv_wg_starting")
    port = int(st.get("port") or 0)
    if st.get("running"):
        address = str(st.get("endpoint") or "")
        words = (tr("srv_wg_running", port=port, address=address) if address
                 else tr("srv_wg_no_address", port=port))
        if st.get("router") is not None:
            from .set_home_run import router_text
            words += " " + router_text(st["router"], port)
        return words
    why = str(st.get("why") or "")
    if why == wg.PORT_IN_USE:
        return tr("srv_wg_port_taken", port=port)
    return tr("srv_wg_failed") if why else tr("srv_wg_starting")


def clean_host(text: str) -> str:
    return text.strip().rstrip(".").lower()


def rows(ctx: SettingsContext, c: Any, on: ToggleSwitch,
         advanced: Callable[[], bool] | None = None,
         more: Callable[[], bool] | None = None
         ) -> Callable[[Callable[[str, str], Any]], bool]:
    """The rows on *c*, shown while *on* (server mode) is - and *more()*,
    where they are folded away under the card's More; their commit (put)
    -> whether anything was written.
    With *advanced*, the name of one's own is put on the card only by the
    commit's ``advanced_rows()`` - where the page's Advanced begins - and
    shown only while *advanced()* holds."""
    from ..core import wireguard as wg
    win = ctx.win
    settings = win.settings
    available = wg.program() is not None

    def api_of() -> Any:
        return getattr(getattr(win, "_home", None), "api", None)

    switch = ToggleSwitch(wg.is_on(settings))
    shown = [switch.isChecked()]
    switch.setAccessibleName(tr("srv_wg"))
    switch_row = c.row(tr("srv_wg"), switch, tr("srv_wg_hint"),
                       search="WireGuard VPN tunnel QR code phone laptop away key private")
    state = c.note("")
    host = QLineEdit(wg.host_of(settings))
    host.setPlaceholderText("myhome.duckdns.org")
    host.setAccessibleName(tr("srv_wg_host"))
    host.setMaxLength(253)
    devices = QPushButton(tr("srv_wg_devices_btn"))
    devices.setAccessibleName(tr("srv_wg_devices"))

    def base() -> bool:
        return available and on.isChecked() and (more is None or more())

    def typed_bad() -> bool:
        text = clean_host(host.text())
        return bool(text) and not wg.host_ok(text)

    def host_rows() -> None:
        named = advanced or (lambda: True)
        # Under Advanced, away from the switch: named with WireGuard.
        label = tr("srv_wg_host") if advanced is None else \
            f"{tr('srv_wg')} \u00b7 {tr('srv_wg_host')}"
        host_row = c.row(label, host, tr("srv_wg_host_hint"),
                         stretch_control=True,
                         search="WireGuard DNS dynamic DDNS domain name endpoint address")
        host_bad = c.note(tr("srv_wg_host_bad"))
        c.shown_if(host_row, lambda: base() and switch.isChecked() and named())
        c.shown_if(host_bad.parentWidget(),
                   lambda: base() and switch.isChecked() and named() and typed_bad())

    c.shown_if(switch_row, base)
    c.shown_if(state.parentWidget(),
               lambda: base() and switch.isChecked() and bool(state.text()))
    if advanced is None:
        host_rows()
    devices_row = c.row(tr("srv_wg_devices"), devices, tr("srv_wg_devices_hint"),
                        search="WireGuard add device phone laptop QR code remove")
    c.shown_if(devices_row, lambda: base() and switch.isChecked())
    host.textChanged.connect(lambda _t: c.refresh())

    def state_words() -> None:
        if sip.isdeleted(state):
            return
        if not (base() and switch.isChecked()):
            text = ""
        else:
            api = api_of()
            try:
                st = api.wg_state() if api is not None else None
            except Exception:  # noqa: BLE001 - said as starting
                st = None
            text = state_text(st)
        if state.text() != text:
            state.setText(text)
            c.refresh()
    look = QTimer(state)
    look.setInterval(LOOK_MS)
    look.timeout.connect(state_words)
    look.start()

    def toggled(want: bool) -> None:
        if want and not wg.is_on(settings):
            from . import message_box
            if not message_box.confirm(ctx.dialog, tr("srv_wg"),
                                       tr("srv_wg_what") + "\n\n" + tr("srv_wg_ask"),
                                       default_yes=False):
                switch.blockSignals(True)
                switch.setChecked(False)
                switch.blockSignals(False)
        state_words()
        c.refresh()
    switch.toggled.connect(toggled)

    def open_devices() -> None:
        from .wg_devices import WgDevicesDialog
        dialog = WgDevicesDialog(ctx.dialog, api_of, win.pool)
        dialog.exec()
        dialog.deleteLater()
    devices.clicked.connect(lambda _c=False: open_devices())
    state_words()

    def commit(put: Callable[[str, str], Any]) -> bool:
        wrote = False
        want, stored = switch.isChecked(), wg.is_on(settings)
        if want != shown[0] and want != stored:
            if put(wg.K_ON, "true" if want else "false") is False:
                switch.setChecked(stored)
            else:
                wrote = True
        shown[0] = switch.isChecked()
        text = clean_host(host.text())
        if (not text or wg.host_ok(text)) and text != wg.host_of(settings):
            put(wg.K_HOST, text)
            wrote = True
        if wrote:
            try:
                settings.sync()             # the server's own settings read it
            except Exception:  # noqa: BLE001
                pass
        return wrote

    def follow() -> None:
        """The switch as stored now (the guide turned it on)."""
        stored = wg.is_on(settings)
        switch.blockSignals(True)
        switch.setChecked(stored)
        switch.blockSignals(False)
        shown[0] = stored
        state_words()
        c.refresh()

    commit.follow = follow  # type: ignore[attr-defined]
    commit.switch = switch  # type: ignore[attr-defined]
    commit.host = host  # type: ignore[attr-defined]
    commit.state = state  # type: ignore[attr-defined]
    commit.devices = devices  # type: ignore[attr-defined]
    commit.advanced_rows = host_rows if advanced is not None else (lambda: None)  # type: ignore[attr-defined]
    return commit
