"""Settings > Home server's "This computer as the server": server mode's
switch (services/home_server.K_ON, the household's), out of Nerd since
1.7.4 - what it costs said in the question it asks first -, its page in a
browser, Reach from away with one line of how it stands and the rest folded
under Advanced (``ADVANCED``), the way to its
details, which stay under Nerd > Remote and automation (ui/nerd_settings
``_server_card``), and Your files under it (ui/set_library.py). Built with
the page (ui/set_services.build_home_server), never for a kids profile:
hidden, and Settings' commit refuses the key from one too (ui/mw_settings
``_SERVER_SWITCH``).

An upgrade starts nothing: the switch is read as it ran (home_server.
switch_on, never writing) and settled once - one left on while Nerd was off
turned off, one on with Nerd on kept on (``settle_switch``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlsplit

from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from ..core.workers import run_async
from ..i18n import tr
from .home_tiles import BAD, OFF, OK, WAIT, StatusHead, Tile, TileRow
from .settings_ui import FoldButton, Stepper, ToggleSwitch
from .widgets import as_label

if TYPE_CHECKING:
    from .mw_settings import SettingsContext

class Hooks:
    """What the Home server page's parts tell each other, built in turn
    (ui/set_services.build_home_server): whether this computer is paired
    with a server (*paired*, from ui/mw_home_server.py) and its form to
    pair (*connect*); whether this computer's server is switched on
    (*server_on*) and the way to switch it on, asked first (*serve*)."""

    def __init__(self, page: Any) -> None:
        self.page = page
        self.paired: Callable[[], bool] = lambda: False
        self.connect: Callable[[], None] | None = None
        self.server_on: Callable[[], bool] = lambda: False
        self.serve: Callable[[], None] | None = None

    def refresh(self) -> None:
        """Every section of the page shown as things stand now."""
        for card in list(getattr(self.page, "cards", [])):
            if not sip.isdeleted(card):
                card.refresh()


#: Nerd's settings for the server, as the link row names them.
DETAILS = ("srv_tuners", "nerd_remote_port", "nerd_server_sources", "srv_adult", "srv_xtream",
           "srv_metrics", "srv_open")


def _section_links(page: Any, head: Any, on: ToggleSwitch, *cards: Any) -> None:
    """Local jumps beside this computer's server, never the paired server.

    Focus the heading so Tab continues into the section without activating
    a switch. Search already shows its own matching rows, often on a
    different scroll area, so hide these links even for a whole-page match.
    """
    def jump(title: QLabel) -> None:
        if sip.isdeleted(title) or not on.isChecked() or head._needle:
            return
        if not page.isAncestorOf(title) or not title.isVisibleTo(page):
            return
        title.setFocus(Qt.FocusReason.ShortcutFocusReason)
        page.verticalScrollBar().setValue(title.mapTo(page.body, QPoint()).y() - 12)

    buttons = []
    for card in cards:
        title = card.property("_title")
        button = QPushButton(as_label(title.text() + "  ↓"))
        button.setObjectName("SettingsLink")
        button.setAccessibleName(title.text())
        button.setFlat(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False, target=title: jump(target))
        buttons.append(button)
    row = head.buttons(*buttons)
    head.set_search(row, "")  # the headings themselves are already indexed
    head.shown_if(row, lambda: on.isChecked() and not head._needle)


def build(ctx: SettingsContext, hooks: Hooks | None = None
          ) -> Callable[[Callable[[str, str], Any], set, bool], None] | None:
    """This computer's server on the Home server page, after the paired
    server's cards; its commit (put, changed, final), or None - nothing
    built - for a kids profile. *hooks* what the page's parts tell each
    other (``Hooks``)."""
    from ..services import home_server as hs
    win, page = ctx.win, ctx.pages["home_server"]
    kids = getattr(win, "_profile_kids", None)
    if callable(kids) and kids():
        return None
    settings = win.settings
    hooks = hooks if hooks is not None else Hooks(page)

    # -- how it stands, its page in a browser and its switch. Read without
    # writing: a page only looked at changes nothing (the window's start
    # settled the switch already - home_server.settle_switch).
    head_card = page.card(tr("srv_run_card"))
    # Named only beside the server this computer is paired with.
    head_card.title_if = lambda: hooks.paired()
    on = ToggleSwitch(hs.switch_on(settings))
    on.setAccessibleName(tr("nerd_server"))
    head = StatusHead()
    open_btn = QPushButton(tr("srv_page_btn"))
    open_btn.setAccessibleName(tr("srv_page_btn"))
    open_btn.setToolTip(tr("srv_run_open_hint"))
    head.add(open_btn)
    head.add(on)
    head_row = head_card.widget(head, search=" ".join((
        tr("nerd_server"), tr("nerd_server_hint"), tr("srv_run_card"), tr("srv_addresses"),
        tr("srv_run_open_hint"), "server HDHomeRun Plex Jellyfin Emby Channels DVR tuner "
        "restream VLC Kodi headless --server NAS Threadfin xTeVe connection cost address "
        "browser page playlist")))
    head_card.shown_if(head_row, on.isChecked)
    hooks.server_on = on.isChecked
    hooks.serve = lambda: on.setChecked(True)

    def head_words() -> None:
        if sip.isdeleted(head):
            return
        state, title, line = head_state(win, on.isChecked())
        head.set_state(state, title, line)

    # -- connect a device: the dopeIPTV app, another IPTV app, Plex & co.
    tiles_card = page.card(tr("srv_connect_device"), bare=True)
    app_tile = Tile("play", tr("srv_app"), tr("srv_tile_app"), tr("srv_pair_new"), primary=True)
    web_tile = Tile("network", tr("srv_web_tile"), tr("srv_tile_web"), tr("srv_tile_how"),
                    primary=True)
    iptv_tile = Tile("tv", tr("srv_iptv"), tr("srv_tile_iptv"), tr("srv_xtream_make"),
                     primary=True)
    media_tile = Tile("film", "Plex · Jellyfin · Emby", tr("srv_tile_media"), tr("srv_tile_how"))
    tiles = TileRow([app_tile, web_tile, iptv_tile, media_tile])
    tiles_row = tiles_card.widget(tiles, search=" ".join((
        tr("srv_app"), tr("srv_tile_app"), tr("srv_pair_title"), tr("srv_web_tile"),
        tr("srv_tile_web"), tr("srv_web"), tr("srv_iptv"),
        tr("srv_iptv_sub"), tr("srv_tile_iptv"), tr("srv_xtream"), tr("srv_tile_media"),
        "pair code QR phone tablet TV computer web browser web player /web/ IPTV app VLC "
        "Kodi Xtream login password playlist m3u Plex Jellyfin Emby HDHomeRun tuner XMLTV "
        "guide")))
    tiles_card.shown_if(tiles_row, on.isChecked)
    # -- the devices paired with it, each with Remove… (ui/set_home_devices.py)
    from . import set_home_devices
    set_home_devices.card(ctx, page, on)

    def api_of() -> Any:
        srv = getattr(win, "_home", None)
        return getattr(srv, "api", None) if srv is not None and srv.running else None

    def base_of() -> str:
        srv = getattr(win, "_home", None)
        if srv is None or not srv.running:
            return ""
        return str(srv.for_others(srv.base()))

    def addresses() -> dict[str, str]:
        srv = getattr(win, "_home", None)
        base = base_of()
        if srv is None or not base:
            return {}
        out = dict(srv.addresses(base))
        out["plex"] = urlsplit(base).netloc
        return out

    def xtream_on() -> bool:
        return hs.read_flag(settings.value(hs.K_XTREAM, False))

    def turn_on_xtream() -> None:
        settings.setValue(hs.K_XTREAM, "true")
        try:
            settings.sync()             # the server's own settings read it
        except Exception:  # noqa: BLE001
            pass
        apply = getattr(win, "_server_apply", None)
        if callable(apply):
            apply()
        follow = ctx.page_follows.get("nerd")
        if callable(follow):
            follow({hs.K_XTREAM})

    def web_on() -> bool:
        return hs.read_flag(settings.value(hs.K_WEB, False))

    def turn_on_web() -> None:
        settings.setValue(hs.K_WEB, "true")
        try:
            settings.sync()             # the server's own settings read it
        except Exception:  # noqa: BLE001
            pass
        apply = getattr(win, "_server_apply", None)
        if callable(apply):
            apply()
        follow = ctx.page_follows.get("nerd")
        if callable(follow):
            follow({hs.K_WEB})

    def open_pair() -> None:
        from .home_connect import PairDialog
        dialog = PairDialog(ctx.dialog, api_of, win.pool)
        dialog.exec()
        dialog.deleteLater()
        refresh_all()

    def open_login() -> None:
        from .home_connect import LoginDialog
        dialog = LoginDialog(ctx.dialog, api_of, win.pool, xtream_on, turn_on_xtream, base_of,
                             lambda: addresses().get("playlist", ""))
        dialog.exec()
        dialog.deleteLater()

    def open_web() -> None:
        from . import web_asks_ui
        from ..core.xdg import open_url
        from .home_connect import WebDialog
        dialog = WebDialog(ctx.dialog, api_of, win.pool, web_on, turn_on_web,
                           lambda: web_asks_ui.asks_of(win), lambda: None, open_url)
        web_asks_ui.hold(win, True)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
            web_asks_ui.hold(win, False)

    def open_media() -> None:
        got = addresses()
        if not got:
            flash(media_tile.button, tr("srv_starting_wait"))
            return
        from .home_connect import MediaDialog
        dialog = MediaDialog(ctx.dialog, got)
        dialog.exec()
        dialog.deleteLater()
    app_tile.button.clicked.connect(lambda _c=False: open_pair())
    web_tile.button.clicked.connect(lambda _c=False: open_web())
    iptv_tile.button.clicked.connect(lambda _c=False: open_login())
    media_tile.button.clicked.connect(lambda _c=False: open_media())

    # -- away from home: the guide for a phone (ui/away_guide.py), wherever
    # WireGuard is part of the build; Reach from away and WireGuard's own
    # rows folded under More, and their details under Advanced in there.
    c = page.card(tr("srv_away_card"))
    from ..core import wireguard as wg_core
    guide_btn = QPushButton(tr("guide_away_start"))
    guide_btn.setAccessibleName(tr("guide_away_title"))
    wg_chip = QLabel("")
    wg_chip.setObjectName("HomeChip")
    wg_chip.setTextFormat(Qt.TextFormat.PlainText)
    wg_chip.setVisible(False)
    guide_row = c.row(tr("guide_away_title"), guide_btn, tr("guide_away_hint"),
                      search="phone mobile away travel outside holiday WireGuard IPTV "
                             "app guide QR step by step", badge=wg_chip)
    c.shown_if(guide_row, lambda: on.isChecked() and wg_core.program() is not None)
    more = FoldButton(tr("srv_away_more"))
    more_holder = QWidget()
    mh = QHBoxLayout(more_holder)
    mh.setContentsMargins(0, 0, 0, 0)
    mh.addWidget(more)
    mh.addStretch(1)
    more_row = c.widget(more_holder, search=" ".join((tr("srv_away_more"), tr("srv_away"),
                                                       tr("srv_wg"), tr("srv_check"))))
    c.shown_if(more_row, on.isChecked)
    more.toggled.connect(lambda _v: c.refresh())

    def more_open() -> bool:
        return more.isChecked() or c.searching()

    def refresh_all() -> None:
        hooks.refresh()

    def server_toggled(want: bool) -> None:
        # Asked first, what it costs in the question (one connection per
        # channel a device watches): a switch only looked at asks nothing.
        if want and not hs.switch_on(settings):
            from . import message_box
            if not message_box.confirm(ctx.dialog, tr("srv_run_q"), run_question(),
                                       default_yes=False):
                on.blockSignals(True)
                on.setChecked(False)
                on.blockSignals(False)
        head_words()
        refresh_all()
    on.toggled.connect(server_toggled)

    def open_guide() -> None:
        from ..services import away_guide
        from .away_guide import AwayGuide

        def put(key: str, value: str) -> bool:
            settings.setValue(key, value)
            return True

        def turn_on() -> set[str]:
            wrote = away_guide.turn_on(settings, put)
            try:
                settings.sync()             # the server's own settings read it
            except Exception:  # noqa: BLE001
                pass
            for name in ("_server_apply", "_server_remote_apply"):
                apply = getattr(win, name, None)
                if callable(apply):
                    apply()
            return wrote
        dialog = AwayGuide(ctx.dialog, settings, turn_on, lambda: guide_state(win),
                           lambda: getattr(getattr(win, "_home", None), "api", None), win.pool)
        dialog.exec()
        wrote = dialog.wrote
        dialog.deleteLater()
        # The page shows what is stored now: its commit never writes back
        # what the guide turned on.
        on.blockSignals(True)
        on.setChecked(hs.switch_on(settings))
        on.blockSignals(False)
        wg_commit.follow()
        follow = ctx.page_follows.get("nerd")
        if wrote and callable(follow):
            follow(wrote)
        head_words()
        refresh_all()
    guide_btn.clicked.connect(lambda _c=False: open_guide())

    def chip_words() -> None:
        if sip.isdeleted(wg_chip):
            return
        text = ""
        if on.isChecked() and wg_commit.switch.isChecked():
            api = getattr(getattr(win, "_home", None), "api", None)
            try:
                st = api.wg_state() if api is not None else None
            except Exception:  # noqa: BLE001 - said as nothing
                st = None
            if st and st.get("running"):
                text = wg_chip_text(len(st.get("devices") or []))
        if wg_chip.text() != text:
            wg_chip.setText(text)
            wg_chip.setVisible(bool(text))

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
    # How it stands, in one line: reached, not reached, or not checked -
    # dopeiptv.org asked to connect back once (core/meet.check), only on the
    # person's press, on a worker - never by itself.
    check_btn = QPushButton(tr("srv_check_now"))
    check_btn.setAccessibleName(tr("srv_check_now"))
    check_row = c.row(reach_text(None), check_btn, tr("srv_check_hint"),
                      search="check test reach reached internet outside port forward router "
                             "firewall dopeiptv.org " + tr("srv_check"))
    check_said = check_row.hint_label
    # WireGuard, the other way from away (ui/set_wireguard.py): its switch
    # and devices here, its name of one's own under Advanced. It needs
    # nothing of Reach from away.
    from . import set_wireguard

    def away_on() -> bool:
        return on.isChecked() and away.isChecked()

    fold = FoldButton(tr("srv_advanced"))
    wg_commit = set_wireguard.rows(ctx, c, on, advanced=lambda: advanced(), more=more_open)

    def wg_on() -> bool:
        return on.isChecked() and wg_commit.switch.isChecked() and wg_core.program() is not None
    holder = QWidget()
    h = QHBoxLayout(holder)
    h.setContentsMargins(0, 0, 0, 0)
    h.addWidget(fold)
    h.addStretch(1)
    fold_row = c.widget(holder, search=tr("srv_advanced") + " " + ADVANCED)

    def advanced() -> bool:
        return (away_on() or wg_on()) and more_open() and (fold.isChecked() or c.searching())

    def away_advanced() -> bool:
        return away_on() and advanced()

    # -- under Advanced: where devices away find it, the router's port, the
    # router asked to let it in, a WireGuard name of one's own.
    where = c.note("")
    forward = Stepper(lo=0, hi=65535, value=_forwarded(settings, port_here), width=140)
    forward.spin.setAccessibleName(tr("srv_away_port"))
    port_row = c.row(tr("srv_away_port"), forward, tr("srv_away_port_hint", port=port_here),
                     search="router port forward NAT")
    # The router asked to let it in (providers/port_map.py): asked first,
    # this computer's alone, in force only while devices away are let in.
    router = ToggleSwitch(remote_find.router_on(settings))
    router_shown = [router.isChecked()]
    router.setAccessibleName(tr("srv_router"))
    router_row = c.row(tr("srv_router"), router, tr("srv_router_hint"),
                       search="UPnP PCP NAT-PMP router port forward firewall IPv6 pinhole open")
    state = c.note("")
    wg_commit.advanced_rows()
    c.shown_if(away_row, lambda: on.isChecked() and more_open())
    c.shown_if(check_row, lambda: away_on() and more_open())
    c.shown_if(fold_row, lambda: (away_on() or wg_on()) and more_open())
    c.shown_if(where.parentWidget(), away_advanced)
    c.shown_if(port_row, away_advanced)
    c.shown_if(router_row, away_advanced)
    c.shown_if(state.parentWidget(), lambda: away_advanced() and router.isChecked())
    fold.toggled.connect(lambda _v: c.refresh())

    def router_words() -> None:
        if sip.isdeleted(state):
            return
        api = getattr(getattr(win, "_home", None), "api", None)
        text = router_text(api.router_state() if api is not None else None,
                           forward.spin.value() or port_here)
        if state.text() != text:
            state.setText(text)

    def router_toggled(want: bool) -> None:
        if want and not remote_find.router_on(settings):
            from . import message_box
            if not message_box.confirm(ctx.dialog, tr("srv_router"),
                                       tr("srv_router_ask",
                                          port=forward.spin.value() or port_here),
                                       default_yes=False):
                router.blockSignals(True)
                router.setChecked(False)
                router.blockSignals(False)
        router_words()
        c.refresh()
    router.toggled.connect(router_toggled)
    look = QTimer(state)
    look.setInterval(1000)
    look.timeout.connect(router_words)
    look.timeout.connect(lambda: where_words(fresh=False))
    look.timeout.connect(head_words)
    look.timeout.connect(chip_words)
    look.start()
    router_words()
    head_words()
    chip_words()
    v6_seen: list[list[str]] = [[]]

    def where_words(fresh: bool = True) -> None:
        if sip.isdeleted(where):
            return
        if fresh:
            v6_seen[0] = remote_find.global_ipv6()
        api = getattr(getattr(win, "_home", None), "api", None)
        text = where_text(v6_seen[0], getattr(api, "outside_v4", None))
        if where.text() != text:
            where.setText(text)

    def say_check(words: str, got: Any = None) -> None:
        if sip.isdeleted(check_said):
            return
        if got is not None:
            check_row.label.setText(reach_text(got))
        check_said.setText(words)
        c.refresh()

    def checked(got: Any) -> None:
        if sip.isdeleted(check_btn):
            return
        check_btn.setEnabled(True)
        say_check(check_text(got), got)

    def check_now() -> None:
        api = getattr(getattr(win, "_home", None), "api", None)
        if api is None or not getattr(api, "running", False) or not getattr(api, "remote", False):
            say_check(tr("srv_check_wait"))
            return
        check_btn.setEnabled(False)
        say_check(tr("srv_check_busy"))
        run_async(win.pool, reach, checked, lambda _m: checked(("error", "", "", 0)), api)
    check_btn.clicked.connect(lambda _c=False: check_now())

    def away_toggled(want: bool) -> None:
        if want and not remote_find.remote_on(settings):
            from . import message_box
            if not message_box.confirm(ctx.dialog, tr("srv_away"), away_question(),
                                       default_yes=False, danger=True):
                away.blockSignals(True)
                away.setChecked(False)
                away.blockSignals(False)
        where_words()
        c.refresh()
    away.toggled.connect(away_toggled)
    where_words()

    def open_page() -> None:
        # The server's page on loopback, no secret in its address: the
        # browser then asked about in the window (ui/mw_server.py).
        opener = getattr(win, "_server_open_page", None)
        if not callable(opener) or not opener():
            flash(open_btn, tr("nerd_ck_server_off"))
    open_btn.clicked.connect(lambda _c=False: open_page())
    # Nerd's details for the server under its head, as every page's link
    # to Nerd: while Nerd is on (its port is chosen before it starts).
    names = [tr(k) for k in DETAILS]
    ctx.nerd_link(head_card, "set_link_server", names, "serve")
    # Your files, shared with the paired devices (ui/set_library.py).
    from . import set_library
    lib_commit = set_library.card(ctx, page, on)
    files = page.cards[-1]
    # The other networks at home (VLANs), Nerd on or off (ui/set_home_nets.py).
    from . import set_home_nets
    nets_commit = set_home_nets.card(ctx, page)
    _section_links(page, head_card, on, tiles_card, c, files, page.cards[-1])

    def commit(put: Callable[[str, str], Any], _changed: set, _final: bool) -> None:
        commit_away(put)
        lib_commit(put)
        nets_commit(put)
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
        wrote = commit_router(put)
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
        if wg_commit(put):
            wrote = True
        apply = getattr(win, "_server_remote_apply", None)
        if wrote and callable(apply):
            apply()
    def commit_router(put: Callable[[str, str], Any]) -> bool:
        ask, stored = router.isChecked(), remote_find.router_on(settings)
        if ask == router_shown[0] or ask == stored:
            router_shown[0] = ask
            return False
        if put(remote_find.K_ROUTER, "true" if ask else "false") is False:
            router.setChecked(stored)
            router_shown[0] = stored
            return False
        router_shown[0] = ask
        return True
    commit.switch = on  # type: ignore[attr-defined]
    commit.away = away  # type: ignore[attr-defined]
    commit.router = router  # type: ignore[attr-defined]
    commit.check = check_btn  # type: ignore[attr-defined]
    commit.check_said = check_said  # type: ignore[attr-defined]
    commit.where = where  # type: ignore[attr-defined]
    commit.check_row = check_row  # type: ignore[attr-defined]
    commit.advanced = fold  # type: ignore[attr-defined]
    commit.more = more  # type: ignore[attr-defined]
    commit.port = forward  # type: ignore[attr-defined]
    commit.wg = wg_commit  # type: ignore[attr-defined]
    commit.library = lib_commit  # type: ignore[attr-defined]
    commit.nets = nets_commit  # type: ignore[attr-defined]
    commit.guide = guide_btn  # type: ignore[attr-defined]
    commit.guide_row = guide_row  # type: ignore[attr-defined]
    return commit


def choice_card(ctx: SettingsContext, hooks: Hooks) -> None:
    """The page's first section while this computer is neither paired with
    a server nor one itself: the two ways in, side by side - make this
    computer the server (asked first, what it costs: ``hooks.serve``) or
    use a server one has (the pairing form: ``hooks.connect``). A kids
    profile sees only the second."""
    page = ctx.pages["home_server"]
    kids = getattr(ctx.win, "_profile_kids", None)
    c = page.card(bare=True)
    serve = Tile("screen", tr("srv_start_serve_title"), tr("srv_start_serve_text"),
                 tr("srv_start_serve_btn"), primary=True)
    use = Tile("link", tr("srv_start_use_title"), tr("srv_start_use_text"),
               tr("srv_start_use_btn"))
    row = TileRow([serve, use])
    if callable(kids) and kids():
        row.show_tile(serve, False)
    holder = c.widget(row, search=" ".join((
        tr("srv_start_serve_title"), tr("srv_start_use_title"), tr("nerd_server"),
        tr("nerd_server_hint"), tr("hs_find_row"), tr("hs_address"), tr("hs_code"), tr("hs_pair"),
        "server pair pairing code NAS Docker --server HDHomeRun Plex share connect")))
    c.shown_if(holder, lambda: not hooks.paired() and not hooks.server_on())
    serve.button.clicked.connect(lambda _c=False: hooks.serve() if hooks.serve else None)
    use.button.clicked.connect(lambda _c=False: hooks.connect() if hooks.connect else None)


def other_cards(ctx: SettingsContext, hooks: Hooks) -> None:
    """The page's last sections, one line each: with this computer the
    server, the way to pair with another one too; paired with a server,
    the way to make this computer one too (never for a kids profile)."""
    page = ctx.pages["home_server"]
    a = page.card(tr("hs_card_server"))
    use_btn = QPushButton(tr("srv_start_use_btn"))
    use_btn.setAccessibleName(tr("srv_start_use_title"))
    use_row = a.row(tr("srv_start_use_title"), use_btn, tr("srv_start_use_text"),
                    search="server pair pairing code NAS Docker connect")
    a.shown_if(use_row, lambda: hooks.server_on() and not hooks.paired())
    use_btn.clicked.connect(lambda _c=False: hooks.connect() if hooks.connect else None)
    kids = getattr(ctx.win, "_profile_kids", None)
    if callable(kids) and kids():
        return
    b = page.card(tr("srv_run_card"))
    serve_btn = QPushButton(tr("srv_start_serve_btn"))
    serve_btn.setAccessibleName(tr("srv_also_serve"))
    serve_row = b.row(tr("srv_also_serve"), serve_btn, tr("srv_also_serve_hint"),
                      search="server share channels HDHomeRun Plex " + tr("nerd_server"))
    b.shown_if(serve_row, lambda: hooks.paired() and not hooks.server_on())
    serve_btn.clicked.connect(lambda _c=False: hooks.serve() if hooks.serve else None)


def head_state(win: Any, on: bool) -> tuple[str, str, str]:
    """How this computer's server stands, for its head: the dot's state,
    a few words and the line under them - who watches and the connections
    while it runs, why it could not start, or nothing while it starts."""
    if not on:
        return OFF, tr("nerd_ck_server_off"), ""
    state_of = getattr(win, "_server_state", None)
    try:
        st = state_of() if callable(state_of) else {}
    except Exception:  # noqa: BLE001 - said as starting
        st = {}
    if st.get("running"):
        return OK, tr("srv_head_on"), running_line(win, st.get("status") or {})
    if st.get("taken"):
        return BAD, tr("srv_head_failed"), tr("nerd_ck_server_taken", port=st["taken"])
    if st.get("error"):
        return BAD, tr("srv_head_failed"), tr("nerd_ck_server_down", port=st.get("port", ""))
    return WAIT, tr("srv_head_starting"), ""


def running_line(win: Any, status: dict[str, Any]) -> str:
    """Who watches through the server now, and the account's connections
    in the one sentence the app says them in."""
    seen = {str(v.get("device") or v.get("client") or "")
            for ch in status.get("channels") or [] for v in ch.get("viewers") or []}
    n = len(seen)
    parts = [tr("srv_head_watch_none") if n == 0 else
             tr("srv_head_watch_one") if n == 1 else tr("srv_head_watch", n=n)]
    count, source = getattr(win, "_conn_count_text", None), getattr(win, "_conn_source", None)
    if callable(count) and callable(source):
        try:
            parts.append(count(source()))
        except Exception:  # noqa: BLE001 - the line without it
            pass
    return " \u00b7 ".join(p for p in parts if p)


def wg_chip_text(n: int) -> str:
    """WireGuard on, and how many devices it has."""
    if n <= 0:
        return tr("srv_wg_chip_none")
    return tr("srv_wg_chip_one") if n == 1 else tr("srv_wg_chip", n=n)


def flash(button: QPushButton, words: str) -> None:
    """*words* on *button* a moment, its own back after."""
    label = button.text()
    button.setText(words)
    QTimer.singleShot(1500, lambda: button.setText(label) if not sip.isdeleted(button) else None)


def guide_state(win: Any) -> tuple[bool, bool, dict[str, Any] | None, bool]:
    """How the window's server stands for the guide (ui/away_guide.py):
    running, could not start (an error, its port taken), WireGuard's state
    (None without its API), its API there."""
    srv = getattr(win, "_home", None)
    running = bool(srv is not None and srv.running)
    api = getattr(srv, "api", None) if srv is not None else None
    error = not running and bool(getattr(win, "_home_error", "") or getattr(win, "_home_taken", 0))
    st = api.wg_state() if api is not None else None
    return running, error, st, api is not None


#: What Advanced holds, for the search: a word for one of them shows it.
ADVANCED = ("router port forward NAT UPnP PCP NAT-PMP IPv6 IPv4 address WireGuard name "
            "DNS DuckDNS dynamic")


def run_question() -> str:
    """The question before the server is turned on: what it does, then what
    it costs."""
    return tr("srv_run_what") + "\n\n" + tr("srv_run_cost")


def away_question() -> str:
    """The question before devices away are let in, with the meeting point
    on dopeiptv.org where it is used - never from a modified build."""
    from ..core import build_check
    text = tr("srv_away_ask")
    if build_check.allowed():
        text += "\n\n" + tr("srv_away_meet")
    return text


def reach_text(got: tuple[str, str, str, int] | None) -> str:
    """How it stands from the internet, in the row's line: reached, not
    reached, or not checked (no check yet, or one that could not be made)."""
    what = got[0] if got else ""
    if what == "reached":
        return "\u2713 " + tr("srv_reach_ok")
    if what == "not":
        return tr("srv_reach_no")
    return tr("srv_reach_unknown")


def where_text(v6: list[str], v4: str | None) -> str:
    """Where devices away reach the server: its IPv6 address (or that there
    is none), and the IPv4 address dopeiptv.org sees this network as."""
    parts = [tr("srv_away_v6", address=v6[0]) if v6 else tr("srv_away_no_v6")]
    if v4:
        parts.append(tr("srv_away_v4", address=v4))
    return " ".join(parts)


def reach(api: Any) -> tuple[str, str, str, int]:
    """The check from the internet, on a worker (ServerApi.reach_check):
    ("reached" or "not", "", the address, the port), or ("error", the
    SyncError's kind, "", 0) - it never raises."""
    from ..core import sync
    try:
        address, reached, port = api.reach_check()
    except sync.SyncError as e:
        return ("error", str(getattr(e, "kind", "")), "", 0)
    except Exception:  # noqa: BLE001 - said as a check that could not be made
        return ("error", "", "", 0)
    return ("reached" if reached else "not", "", str(address), int(port))


def check_text(got: tuple[str, str, str, int]) -> str:
    """What the check said, in the person's words."""
    what, kind, address, port = got
    if what == "reached":
        return tr("srv_check_reached", address=address, port=port)
    if what == "not":
        return tr("srv_check_not_reached", address=address, port=port)
    return tr({"inside": "srv_check_inside",
               "modified": "srv_check_modified"}.get(kind, "srv_check_failed"))


#: The ways a router opened it, as named to the person (names, never words).
_WAYS = {"pcp": "PCP", "natpmp": "NAT-PMP", "upnp": "UPnP"}


def router_text(st: dict[str, Any] | None, port: int) -> str:
    """How the router stands, in words (providers/port_map.RouterPort.state;
    None while the server does not ask it)."""
    if st is None:
        return tr("srv_router_wait")
    if st.get("busy") and not st.get("v4") and not st.get("why4"):
        return tr("srv_router_busy")
    parts: list[str] = []
    v4, why4 = st.get("v4"), st.get("why4") or ""
    if v4:
        way = _WAYS.get(v4["way"], v4["way"])
        asked = int(st.get("moved_from") or 0)
        if asked and asked != v4["port"]:
            # The port asked was another device's: the next free one is
            # this computer's - said, since devices away use that one.
            parts.append(tr("srv_router_moved", asked=asked, port=v4["port"], way=way))
        else:
            parts.append(tr("srv_router_v4", port=v4["port"], way=way))
        kind = st.get("kind")
        if kind == "public":
            parts.append(tr("srv_router_public", address=v4["outside"]))
        elif kind == "cgnat":
            parts.append(tr("srv_router_cgnat"))
        elif kind == "private":
            parts.append(tr("srv_router_double", address=v4["outside"]))
    elif why4:
        key = {"none": "srv_router_none", "refused": "srv_router_refused",
               "taken": "srv_router_taken"}.get(why4, "srv_router_failed")
        parts.append(tr(key, port=port))
    v6, why6 = st.get("v6"), st.get("why6") or ""
    if v6:
        parts.append(tr("srv_router_v6", way=_WAYS.get(v6["way"], v6["way"])))
    elif why6:
        parts.append(tr("srv_router_v6_no"))
    return " ".join(parts) or tr("srv_router_busy")


def _forwarded(settings: Any, port_here: int) -> int:
    """The router's port as Settings shows it: 0 where it is the API's own."""
    from ..core import remote_find
    got = remote_find.outside_port(settings, port_here)
    return 0 if got == port_here else got
