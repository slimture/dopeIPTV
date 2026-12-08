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
from .settings_ui import Stepper, ToggleSwitch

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

    # -- devices away (docs/design/remote-access.md, way A): asked before it
    # is turned on, this computer's alone (never synced, never in a backup).
    from ..core import remote_find
    from ..services.server_api import api_port
    port_here = api_port(settings)
    away = ToggleSwitch(remote_find.remote_on(settings))
    shown = [away.isChecked()]          # as stored when last read or written here
    away.setAccessibleName(tr("srv_away"))
    away_row = c.row(tr("srv_away"), away, tr("srv_away_hint"),
                     search="remote away internet outside travel phone mobile IPv6 port forward")
    where = c.note("")
    forward = Stepper(lo=0, hi=65535, value=_forwarded(settings, port_here), width=140)
    forward.spin.setAccessibleName(tr("srv_away_port"))
    port_row = c.row(tr("srv_away_port"), forward, tr("srv_away_port_hint", port=port_here),
                     search="router port forward NAT")
    c.shown_if(away_row, on.isChecked)
    c.shown_if(where.parentWidget(), lambda: on.isChecked() and away.isChecked())
    c.shown_if(port_row, lambda: on.isChecked() and away.isChecked())

    def where_words() -> None:
        if sip.isdeleted(where):
            return
        v6 = remote_find.global_ipv6()
        where.setText(tr("srv_away_v6", address=v6[0]) if v6 else tr("srv_away_no_v6"))

    def away_toggled(want: bool) -> None:
        if want and not remote_find.remote_on(settings):
            from . import message_box
            if not message_box.confirm(ctx.dialog, tr("srv_away"), tr("srv_away_ask"),
                                       default_yes=False, danger=True):
                away.blockSignals(True)
                away.setChecked(False)
                away.blockSignals(False)
        where_words()
        c.refresh()
    away.toggled.connect(away_toggled)
    where_words()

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
        commit_away(put)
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
    def commit_away(put: Callable[[str, str], Any]) -> None:
        want = away.isChecked()
        number = forward.spin.value()
        wrote = False
        stored = remote_find.remote_on(settings)
        if want == shown[0]:
            # Not the person's change here: what is stored is shown - a
            # pairing with "also from away" turned it on meanwhile, and an
            # open Settings never turns that off again.
            if stored != want:
                away.blockSignals(True)
                away.setChecked(stored)
                away.blockSignals(False)
                shown[0] = stored
        elif want != stored:
            if put(remote_find.K_REMOTE, "true" if want else "false") is False:
                away.setChecked(stored)
                shown[0] = stored
                return
            shown[0] = want
            wrote = True
        else:
            shown[0] = want
        if number != _forwarded(settings, port_here):
            put(remote_find.K_REMOTE_PORT, str(number))
            wrote = True
        apply = getattr(win, "_server_remote_apply", None)
        if wrote and callable(apply):
            apply()
    commit.switch = on  # type: ignore[attr-defined]
    commit.away = away  # type: ignore[attr-defined]
    return commit


def _forwarded(settings: Any, port_here: int) -> int:
    """The router's port as Settings shows it: 0 where it is the API's own."""
    from ..core import remote_find
    got = remote_find.outside_port(settings, port_here)
    return 0 if got == port_here else got
