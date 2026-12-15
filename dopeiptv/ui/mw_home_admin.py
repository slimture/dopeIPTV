"""Running the home server from the app (docs/design/server-api.md, step 5
of its build order; core/server_admin.py speaks to it) - for a computer
paired with ``admin`` alone, on Settings > Home server: ui/mw_home_server.py
builds the page and, only as it is built, these parts of it
(``AdminCards``) - nothing of them is imported at the app's start.

**The server's devices**, each with Revoke… - asked first, No the default
(ui/message_box.confirm, *danger*) - never this computer's own: Forget is
the way to leave. Revoked, what that device watches or follows on the
server ends within seconds (services/server_api.ApiServer.revoke). One
that watches and is no child's (server_admin.may_get_control) has a switch
of its own under it, "May control what plays on the server computer" as
pairing asked it: given or taken away at once (server_admin.set_control),
put back where the server refused.

**Browsers asking to watch** in the server's web player (services/
web_asks.py), over the devices: each by the code it shows, its address and
what it says it is - unproven -, with Allow, Allow for a child… (while the
household has kids profiles: which one asked) and Deny; asked again with
the devices while the page shows, never answered by itself.

**The server's settings** ("The server's settings"): read as the page is
shown, sent with Save - only what changed (server_admin.changes), each
source by whether it is served, so the server keeps each one's own
categories. Before a save that opens the tuner to more devices without its
token, or turns channels for adults, the Xtream output, the web player
(services/web_player.py) or /metrics on, the person is asked first, each on its own (No the default); what the server
says back of each is shown as plain text, in the app's words
(server_admin.warning_words). A port the server refuses - the API's own,
another of the app's servers', one in use there - is said as such
(``save_words``).
Never read again while the person edits it: once as the page shows, and
after a save.

**Send the sync code…** only where the server can join sync (its own
``sync.can_join``) and this computer syncs: asked first, the code read
from this computer's settings - never typed, never shown - and sent over
the pinned link alone; a copy saved long ago asked about as the window's
own join asks (``sync_stale_ask``).

Every request off the window's thread (core/workers.run_async), over the
pinned link (core/server_link.py); errors said in plain words; nothing
secret in a log.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from . import message_box

if TYPE_CHECKING:
    from ..core import server_admin as sa_types
    from ..core import server_link as sl_types

#: Step 5's refusals (services/server_settings.py) in the person's words.
_SYNC_WORDS = {"window_host": "hs_adm_sync_window_host", "standby": "hs_adm_sync_standby",
               "demo": "hs_adm_sync_standby", "window_runs": "hs_adm_sync_window_runs",
               "offline": "hs_adm_sync_offline", "sync_on": "hs_adm_sync_on",
               "busy": "hs_adm_sync_busy", "sync_timeout": "hs_adm_sync_slow"}


def _admin() -> Any:
    from ..core import server_admin
    return server_admin


def _plain(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    lbl.setWordWrap(True)
    return lbl


def sync_words(code: str, kind: str = "") -> str:
    """Why the server did not join, in the person's words."""
    if code in _SYNC_WORDS:
        return tr(_SYNC_WORDS[code])
    if code == "sync_failed" and kind in ("read", "newer", "none"):
        return tr(f"sync_err_{kind}")
    if code == "sync_failed" and kind == "modified":
        return tr("hs_adm_sync_modified")
    from .mw_home_server import error_words
    return tr("hs_adm_sync_failed") if code == "sync_failed" else error_words(code)


def save_words(code: str, field: str = "") -> str:
    """Why a save did not take, in words."""
    if code == "port_taken":
        return tr("hs_adm_port_taken")
    if code == "invalid":
        return tr("hs_adm_port_refused") if field == "port" else tr("hs_adm_invalid")
    from .mw_home_server import error_words
    return error_words(code)


#: How far a device's control line is set in under its name.
CONTROL_INDENT = 16


class AdminCards:
    """The admin's parts of the Home server page: built once, filled as the
    server answers."""

    def __init__(self, win: Any, page: Any, dialog: Any,
                 paired_now: Callable[[], sl_types.Paired | None], devices_card: Any,
                 ask_now: Callable[[], None]) -> None:
        from .settings_ui import Chip, ChipGroups, Stepper, ToggleSwitch, hbox
        self.win, self.page, self.d = win, page, dialog
        self.paired_now = paired_now
        self.ask_now = ask_now
        self.now: sa_types.ServerSettings | None = None
        self.busy = False
        #: An ask on its way (one at a time), and the card as last filled -
        #: an answer that comes once the person changed it is not put in.
        self._asking = False
        self._filled: dict[str, Any] | None = None
        self._devs: tuple = ()
        self._switches: dict[str, Any] = {}
        self._chip_ids: list[str] = []
        self._ChipGroups, self._Chip = ChipGroups, Chip

        # -- the devices, each with Revoke…
        self.dev_box = QWidget()
        self.dev_lay = QVBoxLayout(self.dev_box)
        self.dev_lay.setContentsMargins(0, 0, 0, 0)
        self.dev_lay.setSpacing(6)
        self.dev_says = _plain()
        self.dev_lay.addWidget(self.dev_says)
        self.dev_row = devices_card.widget(self.dev_box, search="devices paired revoke")
        devices_card.shown_if(self.dev_row, self._is_admin)

        # -- browsers asking to watch in the web player, over the devices
        self.dev_card = devices_card
        self._asks: tuple = ()
        self.ask_box = QWidget()
        self.ask_lay = QVBoxLayout(self.ask_box)
        self.ask_lay.setContentsMargins(0, 0, 0, 0)
        self.ask_lay.setSpacing(6)
        head = _plain(tr("webp_adm_asks"))
        head.setStyleSheet("font-weight:600;")
        self.ask_lay.addWidget(head)
        self.ask_lay.addWidget(_plain(tr("webp_adm_asks_hint")))
        self.ask_says = _plain()
        self.ask_says.setVisible(False)
        self.ask_lay.addWidget(self.ask_says)
        self.ask_row = devices_card.widget(self.ask_box, search="browser web player ask watch")
        devices_card.shown_if(self.ask_row, lambda: self._is_admin() and bool(self._asks))

        # -- the server's settings
        c = self.card = page.card(tr("hs_adm_card"))
        self.says = _plain(tr("hs_adm_asking"))
        self.says_row = c.widget(self.says, search="server settings")
        self.tuners = Stepper(lo=0, hi=64, value=0)
        self.tuners.setAccessibleName(tr("srv_tuners"))
        self.tuners.spin.setSpecialValueText(tr("nerd_server_tuners_auto"))
        self.tuners_row = c.row(tr("srv_tuners"), self.tuners, " ")
        self.port = Stepper(lo=1024, hi=65535, value=3675, width=140)
        self.port.setAccessibleName(tr("nerd_remote_port"))
        self.port_row = c.row(tr("nerd_remote_port"), self.port, tr("srv_port_hint"),
                              search="port")
        self.adult = ToggleSwitch(False)
        self.adult.setAccessibleName(tr("srv_adult"))
        self.adult_row = c.row(tr("srv_adult"), self.adult, tr("srv_adult_hint"))
        self.open_box = QComboBox()
        for key, words in (("off", "srv_open_off"), ("devices", "srv_open_devices"),
                           ("home", "srv_open_home")):
            self.open_box.addItem(tr(words), key)
        self.open_row = c.row(tr("srv_open"), self.open_box, tr("srv_open_hint"))
        self.hosts = QLineEdit()
        self.hosts.setPlaceholderText("192.168.1.20, 127.0.0.1")
        self.hosts_row = c.row(tr("srv_open_hosts"), self.hosts, tr("srv_open_hosts_hint"))
        self.xtream = ToggleSwitch(False)
        self.xtream.setAccessibleName(tr("srv_xtream"))
        self.xtream_row = c.row(tr("srv_xtream"), self.xtream, tr("srv_xtream_hint"))
        self.web = ToggleSwitch(False)
        self.web.setAccessibleName(tr("srv_web"))
        self.web_row = c.row(tr("srv_web"), self.web, tr("srv_web_hint"))
        self.metrics = ToggleSwitch(False)
        self.metrics.setAccessibleName(tr("srv_metrics"))
        self.metrics_row = c.row(tr("srv_metrics"), self.metrics, tr("srv_metrics_hint"))
        self.before = Stepper(lo=0, hi=30, value=0)
        self.before.setAccessibleName(tr("rec_pad_before"))
        self.before_row = c.row(tr("rec_pad_before"), self.before, tr("rec_pad_before_hint"))
        self.after = Stepper(lo=0, hi=120, value=0)
        self.after.setAccessibleName(tr("rec_pad_after"))
        self.after_row = c.row(tr("rec_pad_after"), self.after, tr("rec_pad_after_hint"))
        self.chip_box = QWidget()
        self.chip_lay = QVBoxLayout(self.chip_box)
        self.chip_lay.setContentsMargins(0, 0, 0, 0)
        self.sources_row = c.row(tr("nerd_server_sources"), self.chip_box,
                                 tr("hs_adm_sources_hint"), stretch_control=True)
        self.facts = _plain()
        self.facts_row = c.widget(self.facts, search="name api port networks")
        self.save_btn = QPushButton(tr("common_save"), objectName="Primary")
        self.save_says = _plain()
        self.save_row = c.layout_row(hbox(self.save_btn, self.save_says))
        self.save_btn.clicked.connect(self.do_save)
        self.rows = (self.tuners_row, self.port_row, self.adult_row, self.open_row,
                     self.hosts_row, self.xtream_row, self.web_row, self.metrics_row,
                     self.before_row, self.after_row, self.sources_row, self.facts_row,
                     self.save_row)
        c.shown_if(self.says_row, self._is_admin)
        for row in self.rows:
            c.shown_if(row, lambda: self._is_admin() and self.now is not None)
        c.shown_if(self.hosts_row, lambda: self._is_admin() and self.now is not None
                   and self.open_box.currentData() == "devices")
        # A server from before the web player has no row of it.
        c.shown_if(self.web_row, lambda: self._is_admin() and self.now is not None
                   and "web" in self.now.rows)
        self.open_box.currentIndexChanged.connect(lambda _i: c.refresh())

        # -- Send the sync code…
        self.sync_btn = QPushButton(tr("hs_adm_sync_send"))
        self.sync_row = c.row(tr("hs_adm_sync"), self.sync_btn, tr("hs_adm_sync_hint"),
                              search="sync code sources")
        c.shown_if(self.sync_row, lambda: self._is_admin() and self.now is not None
                   and self.now.can_join)
        self.sync_btn.clicked.connect(self.do_sync)

    # -- state -------------------------------------------------------------------------------
    def _is_admin(self) -> bool:
        p = self.paired_now()
        return p is not None and p.may("admin") and not p.kids

    def alive(self) -> bool:
        return not sip.isdeleted(self.page) and not sip.isdeleted(self.says)

    def refresh(self) -> None:
        self.card.refresh()

    # -- the devices ---------------------------------------------------------------------------
    def devices_in(self, devs: list, p: sl_types.Paired) -> None:
        """The server's devices as last asked: drawn again only when they
        changed, so a button under the keyboard stays where it is."""
        # Control left out of what redraws them: its switch is set where it
        # stands, so the switch under the keyboard stays where it is.
        key = tuple((x.id, x.name, x.kind, tuple(s for s in x.scopes if s != "control"))
                    for x in devs) + (p.device,)
        if sip.isdeleted(self.dev_box):
            return
        if key == self._devs:
            for x in devs:
                sw = self._switches.get(x.id)
                if sw is not None and not sip.isdeleted(sw) and sw.isEnabled():
                    sw.blockSignals(True)
                    sw.setChecked("control" in x.scopes)
                    sw.blockSignals(False)
            return
        self._devs = key
        self._switches = {}
        while self.dev_lay.count() > 1:
            item = self.dev_lay.takeAt(1)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        self.dev_says.setText("" if devs else tr("hs_adm_no_devices"))
        self.dev_says.setVisible(not devs)
        sa = _admin()
        for x in devs:
            row = QWidget()
            col = QVBoxLayout(row)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(4)
            h = QHBoxLayout()
            h.setContentsMargins(0, 0, 0, 0)
            # Control has a switch of its own where it can be changed.
            switch = x.id != p.device and sa.may_get_control(x)
            scopes = [s for s in x.scopes if not (switch and s == "control")]
            words = f"{x.name} · {x.kind} · {', '.join(scopes)}"
            if x.id == p.device:
                words += " · " + tr("hs_this_computer")
            lbl = _plain(words)
            h.addWidget(lbl, 1)
            if x.id != p.device:
                btn = QPushButton(tr("hs_adm_revoke"))
                btn.setAccessibleName(f"{tr('hs_adm_revoke')} {x.name}")
                btn.clicked.connect(lambda _c=False, dev=x: self.do_revoke(dev))
                h.addWidget(btn, 0)
            col.addLayout(h)
            if switch:
                line, self._switches[x.id] = self._control_line(x)
                col.addLayout(line)
            self.dev_lay.addWidget(row)

    # -- browsers asking to watch ---------------------------------------------------------------
    def web_asks_in(self, asks: sa_types.WebAsks | None) -> None:
        """The browsers asking to watch as last asked (None: a server from
        before the web player): drawn again only when they changed."""
        if sip.isdeleted(self.ask_box):
            return
        items = asks.items if asks is not None else ()
        profiles = asks.profiles if asks is not None else ()
        key = tuple((a.code, a.who, a.browser) for a in items) + (profiles,)
        if key == self._asks or (not items and not self._asks):
            return
        self._asks = key if items else ()
        while self.ask_lay.count() > 3:
            item = self.ask_lay.takeAt(3)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        for a in items:
            self.ask_lay.addWidget(self._ask_line(a, profiles))
        self.dev_card.refresh()

    def _ask_line(self, a: Any, profiles: tuple) -> QWidget:
        from .widgets import parts_line
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        where = "localhost (127.0.0.1)" if a.who in ("127.0.0.1", "::1") else a.who
        # Its code and address kept whole; what it says it is on a line of
        # its own, free to wrap.
        said = "\n" + tr("webp_ask_says", browser=a.browser) if a.browser else ""
        lbl = _plain(parts_line([a.code, where]) + said)
        h.addWidget(lbl, 1)
        buttons = [(tr("srv_allow"), lambda _c=False: self.do_decide(a, True))]
        if profiles:
            buttons.append((tr("webp_ask_allow_kid"),
                            lambda _c=False: self.do_decide(a, True, profiles)))
        buttons.append((tr("srv_deny"), lambda _c=False: self.do_decide(a, False)))
        for words, act in buttons:
            btn = QPushButton(words)
            btn.setAccessibleName(f"{words} {a.code}")
            btn.clicked.connect(act)
            h.addWidget(btn, 0)
        return row

    def do_decide(self, a: Any, allow: bool, profiles: tuple = ()) -> None:
        """This admin's answer for the browser showing *a*'s code - for a
        child, the kids profile picked first (none picked: nothing sent)."""
        p = self.paired_now()
        if p is None or not self._is_admin():
            return
        profile = ""
        if allow and profiles:
            names = [name for _pid, name in profiles]
            got, ok = message_box.get_item(self.d, tr("webp_ask_kid_title"),
                                           tr("webp_ask_kid_label"), names)
            if not ok or got not in names:
                return
            profile = profiles[names.index(got)][0]
        sa = _admin()

        def done(got: tuple) -> None:
            if not self.alive() or sip.isdeleted(self.ask_says):
                return
            if got[0] != "ok":
                from .mw_home_server import error_words
                self.ask_says.setText(error_words(got[1]))
            elif not got[1]:
                self.ask_says.setText(tr("webp_ask_ran_out"))
            else:
                log.info("home server: a browser %s to watch from this computer%s",
                         "allowed" if allow else "denied", " (for a kids profile)" if profile else "")
                self.ask_says.setText("")
            self.ask_says.setVisible(bool(self.ask_says.text()))
            self.ask_now()
        run_async(self.win.pool, self._try(lambda: sa.decide_web(p, a.code, allow, profile)),
                  done, lambda _m: done(("err", "bad_answer")))

    def _control_line(self, dev: Any) -> tuple[QHBoxLayout, Any]:
        """"May control what plays on the server computer", changed for
        *dev* after pairing - the pairing form's words and hint."""
        from .settings_ui import ToggleSwitch
        from .theme import P
        line = QHBoxLayout()
        # Set in under its device, in the muted ink: it is the device's.
        line.setContentsMargins(CONTROL_INDENT, 0, 0, 0)
        words = _plain(tr("srv_pair_control"))
        words.setToolTip(tr("srv_pair_control_hint"))
        words.setStyleSheet(f"font-size:12px; color:{P['text2']};")
        on = ToggleSwitch("control" in dev.scopes)
        on.setAccessibleName(f"{tr('srv_pair_control')} {dev.name}")
        on.setAccessibleDescription(tr("srv_pair_control_hint"))
        on.setToolTip(tr("srv_pair_control_hint"))
        on.toggled.connect(lambda want, d=dev, sw=on: self.do_control(d, want, sw))
        line.addWidget(words, 1)
        line.addWidget(on, 0)
        return line, on

    def do_control(self, dev: Any, want: bool, switch: Any) -> None:
        """Control given or taken away on the server: the switch held while
        the server answers, put back where it was refused."""
        p = self.paired_now()
        if p is None or dev.id == p.device:
            return
        switch.setEnabled(False)
        sa = _admin()

        def put_back() -> None:
            if not sip.isdeleted(switch):
                switch.blockSignals(True)
                switch.setChecked(not want)
                switch.blockSignals(False)
                switch.setEnabled(True)

        def done(got: tuple) -> None:
            if not self.alive():
                return
            if got[0] != "ok":
                from .mw_home_server import error_words
                put_back()
                self.dev_says.setText(error_words(got[1]))
                self.dev_says.setVisible(True)
                return
            log.info("home server: a device's control %s from this computer",
                     "given" if want else "taken away")
            if not sip.isdeleted(switch):
                switch.setEnabled(True)
            self.dev_says.setVisible(False)
            self.ask_now()
        run_async(self.win.pool, self._try(lambda: sa.set_control(p, dev.id, want)), done,
                  lambda _m: done(("err", "bad_answer")))

    def do_revoke(self, dev: Any) -> None:
        p = self.paired_now()
        if p is None or dev.id == p.device or self.busy:
            return
        if not message_box.confirm(self.d, tr("hs_adm_revoke_q_title"),
                                   tr("hs_adm_revoke_q", name=dev.name), danger=True,
                                   default_yes=False, yes=tr("srv_login_revoke")):
            return
        sa = _admin()

        def done(got: tuple[str, Any]) -> None:
            if not self.alive():
                return
            if got[0] != "ok":
                from .mw_home_server import error_words
                self.dev_says.setText(error_words(got[1]))
                self.dev_says.setVisible(True)
                return
            log.info("home server: a device revoked from this computer")
            self._devs = ()
            self.dev_says.setText(tr("hs_adm_revoked", name=dev.name))
            self.dev_says.setVisible(True)
            self.ask_now()
        run_async(self.win.pool, self._try(lambda: sa.revoke(p, dev.id)), done,
                  lambda _m: done(("err", "bad_answer")))

    # -- the settings --------------------------------------------------------------------------
    @staticmethod
    def _try(fn: Callable[[], Any]) -> Callable[[], tuple[str, Any]]:
        def run() -> tuple[str, Any]:
            from ..core import server_admin, server_link
            try:
                return "ok", fn()
            except server_link.LinkError as e:
                field = e.error.get("field")
                return "err", server_admin.error_code(e), server_admin.sync_kind(e), \
                    server_admin.stale_days(e), field if isinstance(field, str) else ""
        return run  # type: ignore[return-value]

    def edited(self) -> bool:
        """Whether the person changed the card since it was last filled."""
        return self._filled is not None and self.wanted() != self._filled

    def ask(self) -> None:
        """The server's settings asked again (the page shown, a save done):
        one ask at a time, and its answer never put over what the person
        changed meanwhile."""
        p = self.paired_now()
        if p is None or not self._is_admin() or self.busy or self._asking:
            return
        sa = _admin()
        self._asking = True

        def done(got: tuple) -> None:
            self._asking = False
            if not self.alive() or self.paired_now() != p:
                return
            if got[0] != "ok":
                from .mw_home_server import error_words
                self.says.setText(error_words(got[1]))
                return
            if self.now is not None and (self.busy or self.edited()):
                return                  # under the person's edits: Save brings it anew
            self.fill(got[1])
        run_async(self.win.pool, self._try(lambda: sa.get(p)), done,
                  lambda _m: setattr(self, "_asking", False))

    def fill(self, now: sa_types.ServerSettings) -> None:
        """The card as the server's settings are now."""
        self.now = now
        v = now.value
        self.tuners.setValue(int(v("tuners", 0)))
        auto = now.rows.get("tuners")
        if auto is not None and auto.auto is not None:
            self.tuners_row.hint_label.setText(tr("hs_adm_tuners_hint", n=auto.auto))
        self.port.setValue(int(v("port", 3675)))
        self.port.setEnabled(not getattr(now.rows.get("port"), "read_only", True))
        self.adult.setChecked(v("adult", False) is True)
        i = self.open_box.findData(v("open", "off"))
        self.open_box.setCurrentIndex(max(0, i))
        self.hosts.setText(", ".join(v("open_hosts", ())))
        self.xtream.setChecked(v("xtream", False) is True)
        self.web.setChecked(v("web", False) is True)
        self.metrics.setChecked(v("metrics", False) is True)
        self.before.setValue(int(v("padding_before", 0)))
        self.after.setValue(int(v("padding_after", 0)))
        self._fill_sources(v("sources", ()))
        nets = ", ".join(v("vpn_networks", ())) or "-"
        self.facts.setText(tr("hs_adm_facts", name=v("name", "") or "dopeIPTV",
                              port=v("api_port", 0), nets=nets))
        self.says.setText(self.warning_text(now))
        self._filled = self.wanted()
        self.refresh()

    def _fill_sources(self, sources: Any) -> None:
        while self.chip_lay.count():
            item = self.chip_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        self._chip_ids = [s.id for s in sources]
        chips = [self._Chip(s.name, s.served) for s in sources]
        self._chips = chips
        if chips:
            self.chip_lay.addWidget(self._ChipGroups([(tr("nerd_server_sources"), chips)]))

    def warning_text(self, now: sa_types.ServerSettings) -> str:
        sa = _admin()
        lines = []
        for w in now.warnings:
            key, values = sa.warning_words(w)
            lines.append(tr(key, **values))
        return "\n".join(lines) or tr("hs_adm_intro")

    def wanted(self) -> dict[str, Any]:
        from ..services.home_server import parse_open_hosts
        hosts, _bad = parse_open_hosts(self.hosts.text())
        out: dict[str, Any] = {
            "tuners": self.tuners.value(), "port": self.port.value(),
            "adult": self.adult.isChecked(), "open": str(self.open_box.currentData() or "off"),
            "open_hosts": hosts, "xtream": self.xtream.isChecked(), "web": self.web.isChecked(),
            "metrics": self.metrics.isChecked(), "padding_before": self.before.value(),
            "padding_after": self.after.value(),
            "sources": {sid: chip.isChecked()
                        for sid, chip in zip(self._chip_ids, getattr(self, "_chips", []),
                                             strict=False)}}
        return out

    def _say(self, text: str, error: bool = False) -> None:
        if sip.isdeleted(self.save_says):
            return
        from .theme import P
        self.save_says.setText(text)
        self.save_says.setStyleSheet(f"color:{P['error' if error else 'muted']}; font-size:12px;")

    def do_save(self) -> None:
        p, now = self.paired_now(), self.now
        if p is None or now is None or self.busy:
            return
        sa = _admin()
        from ..services.home_server import parse_open_hosts
        _good, bad = parse_open_hosts(self.hosts.text())
        if bad:
            self._say(tr("hs_adm_hosts_bad", what=", ".join(bad[:3])), error=True)
            return
        sent = sa.changes(now, self.wanted())
        if not sent:
            self._say(tr("cli_nothing_changed"))
            return
        for door in sa.widens(now, sent):
            # Each door opened asked about first, No the default.
            if not message_box.confirm(self.d, tr(f"hs_adm_{door}_q_title"), tr(f"hs_adm_{door}_q"),
                                       danger=True, default_yes=False, yes=tr("report_send")):
                return
        self.busy = True
        self.save_btn.setEnabled(False)
        self._say(tr("hs_adm_saving"))
        snap = self.wanted()

        def done(got: tuple) -> None:
            self.busy = False
            if not self.alive():
                return
            self.save_btn.setEnabled(True)
            if got[0] != "ok":
                self._say(save_words(got[1], got[4] if len(got) > 4 else ""), error=True)
                return
            log.info("home server: its settings changed from this computer - %s",
                     ", ".join(sorted(sent)))
            if self.wanted() != snap:
                # Changed again while it was saved: what is kept now is the
                # next Save's starting point, the card as the person left it.
                self.now, self._filled = got[1], snap
            else:
                self.fill(got[1])
            self._say(tr("hs_adm_saved"))
        run_async(self.win.pool, self._try(lambda: sa.save(p, sent)), done,
                  lambda _m: done(("err", "bad_answer")))

    # -- Send the sync code… -------------------------------------------------------------------
    def do_sync(self, stale_ok: bool = False) -> None:
        from ..core import sync
        p, now = self.paired_now(), self.now
        if p is None or now is None or not now.can_join or self.busy:
            return
        raw = sync.code_of(self.win.settings)
        if raw is None:
            message_box.information(self.d, tr("hs_adm_sync"), tr("hs_adm_sync_none"))
            return
        if not stale_ok and not message_box.confirm(
                self.d, tr("hs_adm_sync_q_title"), tr("hs_adm_sync_q", name=p.name),
                default_yes=False, yes=tr("report_send")):
            return
        sa = _admin()
        self.busy = True
        self.sync_btn.setEnabled(False)
        self.says.setText(tr("hs_adm_sync_joining"))

        def done(got: tuple) -> None:
            self.busy = False
            if not self.alive():
                return
            self.sync_btn.setEnabled(True)
            if got[0] == "ok":
                self.says.setText(tr("hs_adm_sync_done", n=got[1]))
                self.win._hs_sources_soon(force=True)
                self.ask()
                return
            code, kind, days = got[1], got[2] if len(got) > 2 else "", \
                got[3] if len(got) > 3 else 0
            if code == "sync_stale":
                if message_box.confirm(self.d, tr("hs_adm_sync_q_title"),
                                       tr("sync_stale_ask", n=days), default_yes=False,
                                       danger=True, yes=tr("report_send")):
                    self.do_sync(stale_ok=True)
                    return
                self.says.setText(tr("sync_err_stale"))
                return
            self.says.setText(sync_words(code, kind))
        # The code itself goes no further than this worker's call: never in
        # a log, a label or an address.
        run_async(self.win.pool, self._try(lambda: sa.join(p, raw, stale_ok)), done,
                  lambda _m: done(("err", "bad_answer")))

