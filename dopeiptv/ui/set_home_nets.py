"""Settings > Home server's "Other networks (VLANs)": the parts of a home
network split in VLANs or subnets that count as home (core/home_net.py,
``nerd_other_networks`` - the name it had under Nerd > Network, which now
links here). The server lets devices there in where it lets the home in -
the web player, the tuner, its discovery -, and "Find on my network" and
the cast window ask each address there directly. Nerd on or off: one list,
the person's own. Its line says what the list comes to as it is typed (a
bad line and why); Search now looks for what answers there. This
computer's alone: never synced, kept in a backup and named before a
restore puts it back (core/backup.py, core/restore_words.py).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from ..core import home_net
from ..i18n import tr
from .nerd_check_line import CheckLine

if TYPE_CHECKING:
    from .mw_settings import SettingsContext

EXAMPLE = "192.168.20.0/24\n192.168.30.10-192.168.30.60\n10.0.40.5"


def card(ctx: SettingsContext, page: Any, *, section: int = 0
         ) -> Callable[[Callable[[str, str], Any]], None]:
    """The card on *page*; its commit: what is typed, stored once changed."""
    from .nerd_settings import text_box
    settings = ctx.win.settings
    stored = str(settings.value(home_net.KEY, "") or "")
    c = page.card(tr("nerd_card_lan"), section=section)
    c.note(tr("srv_nets_intro"))
    box = text_box(stored, EXAMPLE, 3)
    box.setAccessibleName(tr("srv_nets_label"))

    def preview() -> Any:
        return home_net.check_list(box.toPlainText())

    def job() -> Any:
        text = box.toPlainText()
        if not home_net.addresses(text):
            return None
        from ..providers import lan_scan
        return lambda: lan_scan.check_networks(text)
    line = CheckLine(job, tr("nerd_ck_title_lan"), test=True, preview=preview,
                     test_text=tr("nerd_lan_search"))
    box.textChanged.connect(line.changed)
    c.row(tr("srv_nets_label"), box, tr("nerd_lan_nets_hint", prefix=home_net.MAX_PREFIX,
                                          max=home_net.MAX_TOTAL),
          stretch_control=True, below=line,
          search="VLAN subnet other network IoT guest router web player tuner "
                 "mDNS Bonjour SSDP Chromecast DLNA Kodi")
    c.note(tr("nerd_lan_router"))
    c.note(tr("srv_nets_applies"))
    kept = [stored.strip()]

    def commit(put: Callable[[str, str], Any]) -> None:
        text = box.toPlainText().strip()
        if text == kept[0]:
            return
        if put(home_net.KEY, text) is not False:
            kept[0] = text
    commit.box = box  # type: ignore[attr-defined]
    commit.line = line  # type: ignore[attr-defined]
    return commit
