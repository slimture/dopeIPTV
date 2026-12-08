"""Settings > Home server's "This computer as the server": server mode's
switch (services/home_server.K_ON, the household's), out of Nerd since
1.7.4 - what it costs said beside it, its page in a browser, and the way to
its details, which stay under Nerd > Remote and automation (ui/nerd_settings
``_server_card``). Built with the page (ui/set_services.build_home_server),
never for a kids profile: hidden, and Settings' commit refuses the key from
one too (ui/mw_settings ``_SERVER_SWITCH``).

An upgrade starts nothing: the switch is read as it ran (home_server.
switch_on, never writing) and settled once - one left on while Nerd was off
turned off, one on with Nerd on kept on (``settle_switch``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QPushButton

from ..i18n import tr
from .settings_ui import ToggleSwitch

if TYPE_CHECKING:
    from .mw_settings import SettingsContext

#: Nerd's settings for the server, as the link row names them.
DETAILS = ("srv_tuners", "nerd_remote_port", "nerd_server_sources", "srv_adult", "srv_xtream",
           "srv_metrics", "srv_open")


def build(ctx: SettingsContext) -> Callable[[Callable[[str, str], Any], set, bool], None] | None:
    """The card on the Home server page, after the page's own; its commit
    (put, changed, final), or None - nothing built - for a kids profile."""
    from ..services import home_server as hs
    win, page = ctx.win, ctx.pages["home_server"]
    kids = getattr(win, "_profile_kids", None)
    if callable(kids) and kids():
        return None
    settings = win.settings
    c = page.card(tr("srv_run_card"))
    # Read without writing: a page only looked at changes nothing (the
    # window's start settled the switch already - home_server.settle_switch).
    on = ToggleSwitch(hs.switch_on(settings))
    on.setAccessibleName(tr("nerd_server"))
    c.row(tr("nerd_server"), on, tr("nerd_server_hint"),
          search="server HDHomeRun Plex Jellyfin Emby Channels DVR tuner restream VLC Kodi "
                 "headless --server NAS Threadfin xTeVe connection cost")
    cost = c.note(tr("srv_run_cost"))
    cost.setAccessibleName(tr("srv_run_cost"))
    open_btn = QPushButton(tr("nerd_server_open"))
    open_btn.setAccessibleName(tr("nerd_server_open"))
    open_row = c.row(tr("srv_addresses"), open_btn, tr("srv_run_open_hint"),
                     search="address browser page Plex VLC Kodi tuner playlist")
    c.shown_if(open_row, on.isChecked)
    on.toggled.connect(lambda _v: c.refresh())

    def flash(words: str) -> None:
        label = open_btn.text()
        open_btn.setText(words)
        QTimer.singleShot(1500, lambda: open_btn.setText(label)
                          if not sip.isdeleted(open_btn) else None)

    def open_page() -> None:
        # The server's page on loopback, no secret in its address: the
        # browser then asked about in the window (ui/mw_server.py).
        opener = getattr(win, "_server_open_page", None)
        if not callable(opener) or not opener():
            flash(tr("nerd_ck_server_off"))
    open_btn.clicked.connect(lambda _c=False: open_page())
    names = [tr(k) for k in DETAILS]
    ctx.nerd_link(c, "set_link_server", names, "serve")

    def commit(put: Callable[[str, str], Any], _changed: set, _final: bool) -> None:
        want = on.isChecked()
        if want == hs.switch_on(settings):
            return
        # Changed here: settled first, so the switch as written is read as
        # Home server's own - never one from before, Nerd off, turned off.
        hs.settle_switch(settings)
        if put(hs.K_ON, "true" if want else "false") is False:
            on.setChecked(hs.switch_on(settings))
            return
        wrote = {hs.K_ON}
        if want and settings.value(hs.K_OPEN) is None:
            # No door stored: the tuner's as Nerd's card shows it - nobody
            # without its token. Else the server's first start took the
            # switch for one from before 1.6.9 and opened it to every device.
            put(hs.K_OPEN, hs.OPEN_OFF)
            wrote.add(hs.K_OPEN)
        # Nerd's server card, while built, shows what was stored here: its
        # line looks again, its door is what is stored now.
        follow = ctx.page_follows.get("nerd")
        if callable(follow):
            follow(wrote)
    commit.switch = on  # type: ignore[attr-defined]
    return commit
