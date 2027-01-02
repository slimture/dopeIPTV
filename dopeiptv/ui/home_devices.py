"""A home server's paired devices as Settings > Home server shows them,
pure presentation (``DeviceRows``): one row each - its name, then what it
is in plain words (``kind_words``: the dopeIPTV app on a phone, a web
browser, an IPTV app's login...), what it may do (``may_words``), a
child's, and when it was last used (``used_words``, from the day the
server keeps) -, Remove… at its end (never on this computer's own), and
under one that watches and is no child's its switches: "May record on
the server" (server_devices.may_get_record), "May see recordings" - on and
held where it records, which holds it - and "May control what plays on
the server computer" (server_admin.may_get_control). Drawn again only when
the devices changed - what a switch says left out of that, each set where
it stands - so a button under the keyboard stays where it is.

Two backends feed it the same way: a computer paired as the server's
admin over the pinned link (ui/mw_home_admin.py), and the server computer
itself on its own API (ui/set_home_devices.py). Each asks first through
``ask_remove`` - one question, a danger, No the default - and says what
happened in the rows' own line (``say``). Every word plain text, every
control named for a screen reader."""

from __future__ import annotations

from datetime import date
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QDate, QLocale, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .list_place import line_of

#: How far a device's control line is set in under its name.
CONTROL_INDENT = 16
#: Room above and below each device's row.
ROW_PAD = 8

#: What each kind of device is, in words (core/server_devices.KINDS).
_KIND_WORDS = {"desktop": "hs_dev_app_desktop", "phone": "hs_dev_app_phone",
               "tablet": "hs_dev_app_tablet", "apple-tv": "hs_dev_app_apple_tv",
               "android-tv": "hs_dev_app_android_tv", "web": "hs_dev_app_web",
               "cli": "hs_dev_cli", "browser": "srv_login_browser",
               "xtream": "srv_login_xtream", "metrics": "srv_login_metrics",
               "subsonic": "srv_login_subsonic"}


def kind_words(kind: str) -> str:
    return tr(_KIND_WORDS.get(kind, "hs_dev_other"))


def may_words(dev: Any) -> str:
    """What *dev* may do on the server: watch, record or run it; "" for a
    login - its kind says it."""
    scopes = tuple(getattr(dev, "scopes", ()) or ())
    if "admin" in scopes:
        return tr("hs_dev_may_admin")
    return tr("hs_dev_may_record") if "record" in scopes else \
        tr("hs_dev_may_watch") if "watch" in scopes else ""


def used_words(day: str, today: str) -> str:
    """When a device last asked the server, from the day it keeps (UTC,
    "YYYY-MM-DD") against *today*'s: today, yesterday, a few days ago, else
    the date."""
    try:
        then, now = date.fromisoformat(day or ""), date.fromisoformat(today)
    except ValueError:
        return tr("hs_dev_used_never")
    n = (now - then).days
    if n <= 0:
        return tr("hs_dev_used_today")
    if n == 1:
        return tr("hs_dev_used_yesterday")
    if n < 7:
        return tr("hs_dev_used_days", n=n)
    when = QLocale().toString(QDate(then.year, then.month, then.day),
                              QLocale.FormatType.ShortFormat)
    return tr("hs_dev_used_on", date=when)


def facts(dev: Any, today: str, switch: bool = False, own: bool = False,
          rec_switch: bool = False) -> str:
    """The line under a device's name - changing what plays on the server
    computer said only where no switch under it says so (*switch*), nor
    recording there (*rec_switch*)."""
    from .widgets import parts_line
    scopes = tuple(getattr(dev, "scopes", ()) or ())
    control = "control" in scopes and "admin" not in scopes and not switch
    return parts_line([kind_words(str(getattr(dev, "kind", ""))),
                       tr("hs_dev_may_watch") if rec_switch else may_words(dev),
                       tr("hs_dev_may_control") if control else "",
                       tr("hs_dev_kids") if getattr(dev, "kids", False) else "",
                       tr("hs_this_computer") if own else
                       used_words(str(getattr(dev, "seen", "") or ""), today)])


def in_order(devs: list) -> list:
    """The apps and browsers first, then the logins (made, not paired) -
    each as the server keeps them."""
    from ..services.home_server import LOGIN_KINDS
    return sorted(devs, key=lambda d: getattr(d, "kind", "") in LOGIN_KINDS)


def ask_remove(parent: QWidget | None, dev: Any) -> bool:
    """Whether to remove *dev*: asked first, a danger, No the default."""
    from . import message_box
    return message_box.confirm(parent, tr("hs_dev_remove_q_title"),
                               tr("hs_dev_remove_q", name=dev.name), danger=True,
                               default_yes=False, yes=tr("btn_remove"))


def _plain(text: str = "", name: str = "") -> QLabel:
    # A name in Latin letters begins where the row does, right to left too.
    label = QLabel(line_of([text]))
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if name:
        label.setObjectName(name)
    return label


def _today() -> str:
    from ..core.server_devices import today
    return today()


class DeviceRows(QWidget):
    """The devices, a row each, under a line of what happened (``says``).
    *remove* (device), *control*, *record*, *recordings* and *download* (device,
    wanted, its switch) are the backend's; *may_control* whether a device has the switch (by default
    server_admin.may_get_control); *on_shown* is called as it comes into
    sight."""

    def __init__(self, remove: Callable[[Any], None],
                 control: Callable[[Any, bool, Any], None],
                 record: Callable[[Any, bool, Any], None],
                 recordings: Callable[[Any, bool, Any], None],
                 download: Callable[[Any, bool, Any], None],
                 may_control: Callable[[Any], bool] | None = None,
                 today: Callable[[], str] = _today, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._remove, self._control, self._record = remove, control, record
        self._recordings, self._download = recordings, download
        self._may_control = may_control
        self._today = today
        self.on_shown: Callable[[], None] | None = None
        self._key: tuple = ()
        #: Each device's control switch, by its id, its recording one and
        #: the ones for seeing recordings and for keeping files.
        self.switches: dict[str, Any] = {}
        self.rec_switches: dict[str, Any] = {}
        self.see_switches: dict[str, Any] = {}
        self.keep_switches: dict[str, Any] = {}
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)
        self.says = _plain()
        self.says.setVisible(False)
        self.lay.addWidget(self.says)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt hook
        super().showEvent(event)
        if self.on_shown is not None:
            self.on_shown()

    def say(self, text: str) -> None:
        """A line over the devices (what happened), or none."""
        if sip.isdeleted(self.says):
            return
        self.says.setText(text)
        self.says.setVisible(bool(text))

    def forget(self) -> None:
        """The next show_devices draws them again, whatever they are."""
        self._key = ()

    def may_control(self, dev: Any) -> bool:
        if self._may_control is not None:
            return self._may_control(dev)
        from ..core.server_admin import may_get_control
        return may_get_control(dev)

    @staticmethod
    def may_record(dev: Any) -> bool:
        from ..core.server_devices import may_get_record
        return may_get_record(dev)

    @staticmethod
    def may_see(dev: Any) -> bool:
        """Whether *dev* has the switch for seeing recordings."""
        from ..core.server_devices import may_get_record, may_get_recordings
        return may_get_recordings(dev) or may_get_record(dev)

    @staticmethod
    def keeps(dev: Any) -> bool | None:
        """Whether *dev*'s app may keep files; None for one that is not
        asked, and from a server too old to say."""
        from ..core.server_devices import may_get_download
        if not may_get_download(dev):
            return None
        said = getattr(dev, "downloads", None)
        return said() if callable(said) else dev.download

    def show_devices(self, devs: list, own: str = "") -> bool:
        """The devices as last asked - *own* this computer's, without
        Remove or a switch. True when they were drawn again."""
        if sip.isdeleted(self):
            return False
        today = self._today()
        key = tuple((x.id, x.name, x.kind, self.may_record(x) or tuple(
                         s for s in x.scopes if s not in ("control", "recordings")),
                     bool(x.kids), x.seen, self.keeps(x) is None) for x in devs) + (own, today)
        if key == self._key:
            for x in devs:
                for held, scope in ((self.switches, "control"), (self.rec_switches, "record")):
                    sw = held.get(x.id)
                    if sw is not None and not sip.isdeleted(sw) and sw.isEnabled():
                        sw.blockSignals(True)
                        sw.setChecked(scope in x.scopes)
                        sw.blockSignals(False)
                self._see_stands(x)
                sw = self.keep_switches.get(x.id)
                if sw is not None and not sip.isdeleted(sw) and sw.isEnabled():
                    sw.blockSignals(True)
                    sw.setChecked(bool(self.keeps(x)))
                    sw.blockSignals(False)
            return False
        self._key = key
        self.switches, self.rec_switches, self.see_switches = {}, {}, {}
        self.keep_switches = {}
        while self.lay.count() > 1:
            item = self.lay.takeAt(1)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        # What happened last ("Phone was removed.") stays over the new list.
        if not devs:
            self.say(tr("hs_adm_no_devices"))
        elif self.says.text() == tr("hs_adm_no_devices"):
            self.say("")
        for i, x in enumerate(devs):
            if i:
                line = QFrame()
                line.setObjectName("SettingsRowLine")
                line.setFixedHeight(1)
                self.lay.addWidget(line)
            self.lay.addWidget(self._row(x, own, today))
        return True

    def _row(self, dev: Any, own: str, today: str) -> QWidget:
        mine = bool(own) and dev.id == own
        switch = not mine and self.may_control(dev)
        rec = not mine and self.may_record(dev)
        row = QWidget()
        col = QVBoxLayout(row)
        col.setContentsMargins(0, ROW_PAD, 0, ROW_PAD)
        col.setSpacing(6)
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(_plain(dev.name, "SettingsLabel"))
        line = _plain(facts(dev, today, switch, mine, rec), "SettingsHint")
        line.setStyleSheet("font-size:12px;")
        text.addWidget(line)
        h.addLayout(text, 1)
        if not mine:
            btn = QPushButton(tr("hs_dev_remove"))
            btn.setAccessibleName(tr("hs_dev_remove_name", name=dev.name))
            btn.clicked.connect(lambda _c=False, d=dev: self._remove(d))
            h.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(h)
        if rec:
            ctl, self.rec_switches[dev.id] = self._switch_line(
                dev, "hs_dev_record", "record", self._record)
            col.addLayout(ctl)
        if not mine and self.may_see(dev):
            ctl, self.see_switches[dev.id] = self._switch_line(
                dev, "hs_dev_recordings", "recordings", self._recordings)
            col.addLayout(ctl)
            self._see_stands(dev)
        if not mine and self.keeps(dev) is not None:
            ctl, self.keep_switches[dev.id] = self._switch_line(
                dev, "hs_dev_download", "", self._download, on=bool(self.keeps(dev)))
            col.addLayout(ctl)
        if switch:
            ctl, self.switches[dev.id] = self._switch_line(
                dev, "srv_pair_control", "control", self._control)
            col.addLayout(ctl)
        return row

    def _see_stands(self, dev: Any) -> None:
        """The switch for seeing recordings as *dev* has it: on and held
        where it records, its own otherwise - one the server is asked about
        now left alone."""
        sw = self.see_switches.get(dev.id)
        if sw is None or sip.isdeleted(sw) or sw.property("asking"):
            return
        records = "record" in dev.scopes
        sw.blockSignals(True)
        sw.setChecked(records or "recordings" in dev.scopes)
        sw.blockSignals(False)
        sw.setEnabled(not records)

    def _switch_line(self, dev: Any, key: str, scope: str,
                     change: Callable[[Any, bool, Any], None],
                     on: bool | None = None) -> tuple[QHBoxLayout, Any]:
        """What *dev* may (*scope*, or as *on* says), changed after pairing:
        the words *key* and their hint, and the switch."""
        from .settings_ui import ToggleSwitch
        from .theme import P
        line = QHBoxLayout()
        # Set in under its device, in the muted ink: it is the device's.
        line.setContentsMargins(CONTROL_INDENT, 0, 0, 0)
        hint = tr(f"{key}_hint")
        words = _plain(tr(key))
        words.setToolTip(hint)
        words.setStyleSheet(f"font-size:12px; color:{P['text2']};")
        switch = ToggleSwitch(scope in dev.scopes if on is None else on)
        switch.setAccessibleName(f"{tr(key)} {dev.name}")
        switch.setAccessibleDescription(hint)
        switch.setToolTip(hint)
        switch.toggled.connect(lambda want, d=dev, sw=switch: change(d, want, sw))
        line.addWidget(words, 1)
        line.addWidget(switch, 0)
        return line, switch

    @staticmethod
    def ask(switch: Any) -> None:
        """A switch held while the server is asked."""
        switch.setProperty("asking", True)
        switch.setEnabled(False)

    @staticmethod
    def settle(switch: Any, want: bool, ok: bool) -> None:
        """A switch let go once the server answered: put back where
        it was where the server refused."""
        if sip.isdeleted(switch):
            return
        if not ok:
            switch.blockSignals(True)
            switch.setChecked(not want)
            switch.blockSignals(False)
        switch.setProperty("asking", False)
        switch.setEnabled(True)
