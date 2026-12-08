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

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from ..core.workers import run_async
from ..i18n import tr
from .settings_ui import FoldButton, Stepper, ToggleSwitch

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
    open_btn = QPushButton(tr("nerd_server_open"))
    open_btn.setAccessibleName(tr("nerd_server_open"))
    open_row = c.row(tr("srv_addresses"), open_btn, tr("srv_run_open_hint"),
                     search="address browser page Plex VLC Kodi tuner playlist")
    c.shown_if(open_row, on.isChecked)
    # The guide for a phone away (ui/away_guide.py): wherever WireGuard is
    # part of the build, whether server mode is on or not - it turns it on.
    from ..core import wireguard as wg_core
    guide_btn = QPushButton(tr("guide_away_start"))
    guide_btn.setAccessibleName(tr("guide_away_title"))
    guide_row = c.row(tr("guide_away_title"), guide_btn, tr("guide_away_hint"),
                      search="phone mobile away travel outside holiday WireGuard TiviMate IPTV "
                             "Smarters app guide QR step by step")
    c.shown_if(guide_row, lambda: wg_core.program() is not None)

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
        c.refresh()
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
        c.refresh()
    guide_btn.clicked.connect(lambda _c=False: open_guide())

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
    wg_commit = set_wireguard.rows(ctx, c, on, advanced=lambda: advanced())

    def wg_on() -> bool:
        return on.isChecked() and wg_commit.switch.isChecked() and wg_core.program() is not None
    holder = QWidget()
    h = QHBoxLayout(holder)
    h.setContentsMargins(0, 0, 0, 0)
    h.addWidget(fold)
    h.addStretch(1)
    fold_row = c.widget(holder, search=tr("srv_advanced") + " " + ADVANCED)

    def advanced() -> bool:
        return (away_on() or wg_on()) and (fold.isChecked() or c.searching())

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
    c.shown_if(away_row, on.isChecked)
    c.shown_if(check_row, away_on)
    c.shown_if(fold_row, lambda: away_on() or wg_on())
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
    look.start()
    router_words()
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
    # Your files, shared with the paired devices (ui/set_library.py).
    from . import set_library
    lib_commit = set_library.card(ctx, page, on)

    def commit(put: Callable[[str, str], Any], _changed: set, _final: bool) -> None:
        commit_away(put)
        lib_commit(put)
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
    commit.port = forward  # type: ignore[attr-defined]
    commit.wg = wg_commit  # type: ignore[attr-defined]
    commit.library = lib_commit  # type: ignore[attr-defined]
    commit.guide = guide_btn  # type: ignore[attr-defined]
    commit.guide_row = guide_row  # type: ignore[attr-defined]
    return commit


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
        parts.append(tr("srv_router_v4", port=v4["port"], way=_WAYS.get(v4["way"], v4["way"])))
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
