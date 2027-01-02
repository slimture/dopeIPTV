"""Settings > Home server's "Paired devices" on the server computer itself
(``card``, built by ui/set_home_run.build under Connect a device): every
device of the window's own server - the dopeIPTV apps, the web browsers
and the logins it made - as ui/home_devices.DeviceRows draws them for a
paired admin too, each with Remove… (asked first, No the default) and,
under one that watches and is no child's, "May record on the server" and
"May control what plays on the server computer". Shown only while server mode runs here (the window's
``_home`` with its API).

The window's server answers on the API's own settings and lock (ui/
mw_server ``_server_api_start``): the devices read, removed and changed
there on the window's pool (core/workers.run_async), never on its thread -
as the page shows, then every ``LOOK_MS`` while it is in sight, and after
each change. Removed or changed, it is the server computer's window that
did it (``WINDOW``, as the server's page is the page's own device):
services/server_api.ApiServer.revoke ends what the device watches or
follows within seconds."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from .home_devices import DeviceRows, ask_remove, in_order

if TYPE_CHECKING:
    from .mw_settings import SettingsContext

#: How often the list is asked again while it is in sight.
LOOK_MS = 3000


def window_device() -> Any:
    """Who removes or changes a device from here, as the server's log and
    events name it: this computer's window - never stored, never listed."""
    from ..core import server_devices as sd
    return sd.Device("window", "the server computer's window", "desktop", ("admin",), False,
                     "", 0, local=True)


def api_of(win: Any) -> Any:
    """The window's running server's API, or None."""
    srv = getattr(win, "_home", None)
    if srv is None or not getattr(srv, "running", False):
        return None
    return getattr(srv, "api", None)


def listed(api: Any) -> list:
    """Every device the server keeps, the apps and browsers first (on a
    worker: the API's settings under its lock)."""
    return in_order(api.store.devices())


def remove(api: Any, did: str) -> None:
    """Device *did* removed - one gone already is no failure."""
    from ..services.server_api import ApiError
    try:
        api.revoke(did, window_device())
    except ApiError as e:
        if e.status != 404:
            raise


def set_control(api: Any, did: str, want: bool) -> None:
    api.set_control(did, want, window_device())


def set_record(api: Any, did: str, want: bool) -> None:
    api.set_record(did, want, window_device())


def set_recordings(api: Any, did: str, want: bool) -> None:
    api.set_recordings(did, want, window_device())


def set_download(api: Any, did: str, want: bool) -> None:
    api.set_download(did, want, window_device())


def card(ctx: SettingsContext, page: Any, on: Any, *, section: int = 0) -> DeviceRows:
    """The section on *page*, shown while *on* (server mode's switch) is
    and the window's server runs: its rows."""
    win = ctx.win
    c = page.card(tr("hs_card_devices"), section=section)
    hint = c.note(tr("hs_dev_hint"))
    state = {"asking": False, "running": False}

    def running() -> bool:
        return on.isChecked() and api_of(win) is not None

    def ask() -> None:
        api = api_of(win)
        if api is None or state["asking"] or sip.isdeleted(rows):
            return
        state["asking"] = True

        def done(devs: list) -> None:
            state["asking"] = False
            if not sip.isdeleted(rows) and rows.show_devices(devs):
                c.refresh()

        def failed(why: str) -> None:
            state["asking"] = False
            log.debug("server: its devices not read for Settings: %s", why)
        run_async(win.pool, listed, done, failed, api)

    def removing(dev: Any) -> None:
        api = api_of(win)
        if api is None or not ask_remove(ctx.dialog, dev):
            return

        def done(_got: Any) -> None:
            if sip.isdeleted(rows):
                return
            log.info("server: a device removed from this computer's Settings")
            rows.forget()
            rows.say(tr("hs_dev_removed", name=dev.name))
            ask()

        def failed(why: str) -> None:
            log.info("server: a device not removed from Settings: %s", why)
            if not sip.isdeleted(rows):
                rows.say(tr("hs_err_other"))
        run_async(win.pool, remove, done, failed, api, dev.id)

    def changing(change: Any, dev: Any, want: bool, switch: Any) -> None:
        api = api_of(win)
        if api is None:
            DeviceRows.settle(switch, want, False)
            return
        DeviceRows.ask(switch)

        def done(_got: Any) -> None:
            DeviceRows.settle(switch, want, True)
            if not sip.isdeleted(rows):
                rows.say("")
                ask()

        def failed(why: str) -> None:
            log.info("server: what a device may not changed from Settings: %s", why)
            DeviceRows.settle(switch, want, False)
            if not sip.isdeleted(rows):
                rows.say(tr("hs_err_other"))
        run_async(win.pool, change, done, failed, api, dev.id, want)

    rows = DeviceRows(removing, partial(changing, set_control), partial(changing, set_record),
                      partial(changing, set_recordings), partial(changing, set_download))
    rows.on_shown = ask
    row = c.widget(rows, search=" ".join((
        tr("hs_card_devices"), tr("hs_dev_hint"), tr("hs_dev_record"), tr("hs_dev_recordings"),
        tr("hs_dev_download"),
        tr("srv_pair_control"),
        "devices paired phone tablet TV computer browser web player login Xtream Prometheus "
        "Subsonic remove revoke control")))
    c.shown_if(hint.parentWidget(), running)
    c.shown_if(row, running)

    def look() -> None:
        now = running()
        if now != state["running"]:
            state["running"] = now
            c.refresh()
        if now and rows.isVisible():
            ask()
    timer = QTimer(rows)
    timer.setInterval(LOOK_MS)
    timer.timeout.connect(look)
    timer.start()
    state["running"] = running()
    return rows
