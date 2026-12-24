"""Cast to this computer in the window (``_CastRxMixin``): a phone or a
computer at home sends a video or a song with its "Play to" or "Cast to"
and it plays here, in the app's own player (core/cast_receiver.py judges
what a device sends, services/cast_receiver.py serves it).

Off by default (Settings > Casting, ``ON_KEY``). The first time a device
sends something the person is asked - its name and address as plain text,
where the stream is from - Refuse (Enter's and Escape's answer), Play once,
or Always allow this device (``ALLOWED_KEY``: this computer's, never
synced or backed up); the question closes by itself after ``ASK_S`` or
once the device stops or sends something else, and nothing plays while it
is open. A kids profile, or "Who's watching?" still to be answered, plays
nothing sent. What a device sends plays as an address from outside does
(mw_commands' ``_play_address`` under ``_remote_asks``, as the remote API's
play): no History, none of a source's Nerd settings, offline mode's and
private viewing's rules. A device's Pause, Stop, Seek and volume reach the
player only while its own cast plays there (``_cast_rx_plays``)."""
from __future__ import annotations

import time
import uuid
from typing import Any

from ..core.log import log
from ..i18n import tr

ON_KEY = "cast_receiver"
NAME_KEY = "cast_receiver_name"
ALLOWED_KEY = "cast_receiver_allowed"
UUID_KEY = "cast_receiver_uuid"
#: How long the question waits for an answer.
ASK_S = 60.0
TICK_MS = 1000


class _CastRxMixin:
    _cast_rx: Any = None
    #: The address the device's cast plays under in the player ("" none).
    _cast_rx_now = ""
    _cast_rx_timer: Any = None

    def _cast_rx_on(self) -> bool:
        return str(self.settings.value(ON_KEY, "false")) == "true"

    def _cast_rx_udn(self, keep: bool = False) -> str:
        """The receiver's own id; one made here is stored only once it is
        used (*keep*: it starts) - Settings opened and closed writes nothing."""
        try:
            return f"uuid:{uuid.UUID(str(self.settings.value(UUID_KEY, '') or ''))}"
        except ValueError:
            made = self.__dict__.setdefault("_cast_rx_made", str(uuid.uuid4()))
            if keep:
                self.settings.setValue(UUID_KEY, made)
            return f"uuid:{made}"

    def _cast_rx_default(self) -> str:
        """"Computer" and four letters of the receiver's own id: never this
        computer's or its user's name."""
        return f"{tr('castrx_default_name')} {self._cast_rx_udn()[5:9].upper()}"

    def _cast_rx_friendly(self) -> str:
        from ..core.cast_receiver import clean_name
        name = clean_name(self.settings.value(NAME_KEY, "")) or self._cast_rx_default()
        return tr("castrx_friendly", name=name)

    def _cast_rx_apply(self) -> None:
        """On or off as Settings says (at start, after a change); its name
        told again."""
        if not self._cast_rx_on():
            self._cast_rx_stop()
            return
        if self._cast_rx is not None:
            self._cast_rx.friendly = self._cast_rx_friendly()
            return
        from ..core import cast_receiver as cr
        from ..core.workers import on_gui_thread
        from ..services.cast_receiver import CastReceiver
        renderer = cr.Renderer(
            lambda who, name, uri: on_gui_thread(self._cast_rx_asked, who, name, uri),
            lambda name, value: on_gui_thread(self._cast_rx_command, name, value))
        rx = CastReceiver(renderer, self._cast_rx_udn(keep=True), self._cast_rx_friendly())
        if not rx.start():
            return
        self._cast_rx = rx
        if self._cast_rx_timer is None:
            from PyQt6.QtCore import QTimer
            self._cast_rx_timer = QTimer(self)
            self._cast_rx_timer.timeout.connect(self._cast_rx_tick)
        self._cast_rx_timer.start(TICK_MS)

    def _cast_rx_stop(self) -> None:
        """Off: the window's close, or the switch turned off."""
        rx, self._cast_rx = self._cast_rx, None
        if self._cast_rx_timer is not None:
            self._cast_rx_timer.stop()
        self._cast_rx_now = ""
        if rx is not None:
            rx.stop()

    def _cast_rx_plays(self) -> bool:
        """Whether the device's cast is what the player plays now."""
        return bool(self._cast_rx_now and self._media_active()
                    and str(self._playing_key) == self._cast_rx_now)

    def _cast_rx_tick(self) -> None:
        rx = self._cast_rx
        if rx is None:
            return
        from ..core.cast_receiver import Snapshot
        p = self.player
        plays = p is not None and self._cast_rx_plays()
        try:
            snap = Snapshot(playing=plays, paused=plays and bool(getattr(p, "_paused", False)),
                            position=float(p.playback_position()) if plays else 0.0,
                            duration=float(p.playback_duration()) if plays else 0.0,
                            volume=int(p.vol.value()) if p is not None else 100,
                            muted=bool(getattr(p, "_muted", False)))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            snap = Snapshot()
        rx.renderer.update(snap)
        if not plays and not rx.renderer.casting():
            self._cast_rx_now = ""

    # -- a device asks ----------------------------------------------------------------
    def _cast_rx_asked(self, who: str, name: str, uri: str) -> None:
        # Asked after this call returns: no dialog inside an event's delivery.
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(0, lambda: self._cast_rx_decide(who, name, uri))

    def _cast_rx_decide(self, who: str, name: str, uri: str) -> None:
        rx = self._cast_rx
        if rx is None:
            return
        r = rx.renderer
        ok = False
        try:
            ok = r.still_asking(who, uri) and self._cast_rx_let_in(r, who, name, uri)
        finally:
            go = ok and self._cast_rx is rx and r.still_asking(who, uri)
            r.answered(who, uri, go)
        log.info("cast receiver: %s's cast %s", who, "played" if go else "not played")
        if not go:
            return
        self._cast_rx_now = uri
        self._remote_asks = True
        try:
            self.handle_command({"play": uri})
        finally:
            self._remote_asks = False

    def _cast_rx_let_in(self, r: Any, who: str, name: str, uri: str) -> bool:
        """Whether *who* (calling itself *name*) may play *uri*: always for a
        device let in for good, else as the person answers."""
        from ..core import cast_receiver as cr
        from ..core import commands
        if self._profile_locked() or self._profile_kids():
            log.info("cast receiver: nothing sent plays for this profile")
            return False
        allowed = cr.read_allowed(self.settings.value(ALLOWED_KEY, ""))
        device = cr.Device(who, cr.clean(name, cr.DEVICE_NAME_MAX))
        if device in allowed:
            return True
        self._come_forward()
        # The question stays on this computer: the phone remote's hook is
        # for what the phone itself asked.
        phone = self.__dict__.pop("_phone_ask_hook", None)
        try:
            idx = self._choice_dialog(
                tr("castrx_ask_title"),
                tr("castrx_ask_body", device=device.name or tr("castrx_unknown_device"),
                   address=who, host=commands.host_of(uri)),
                [(tr("castrx_refuse"), "primary"), (tr("castrx_once"), "normal"),
                 (tr("castrx_always"), "normal")],
                until=time.time() + ASK_S,
                stay=lambda: self._cast_rx is not None and r.still_asking(who, uri))
        finally:
            if phone is not None:
                self._phone_ask_hook = phone
        if idx == 2:
            self.settings.setValue(ALLOWED_KEY, cr.allowed_text(
                [d for d in allowed if d.address != who] + [device]))
        return idx in (1, 2)

    def _cast_rx_command(self, name: str, value: Any) -> None:
        """A device's Play, Pause, Stop, Seek or volume - only while its own
        cast plays."""
        if not self._cast_rx_plays():
            return
        p = self.player
        if name == "mute":
            if bool(value) != bool(getattr(p, "_muted", False)):
                p.toggle_mute()
        elif name == "volume":
            self._remote_media("volume", float(value) / 100.0)
        elif name == "seek":
            self._remote_media("set_position", float(value))
        elif name in ("play", "pause", "stop"):
            self._remote_media(name)

    # -- Settings > Casting -------------------------------------------------------------
    def _cast_rx_card(self, c: Any, ctx: Any) -> Any:
        """Its rows: the switch, the name on the network, the devices always
        let in forgotten. Gives the page's commit for them."""
        from PyQt6.QtWidgets import QLineEdit, QPushButton

        from ..core import cast_receiver as cr
        on = c.toggle(tr("set_cast_rx"), self._cast_rx_on(), tr("set_cast_rx_hint"))
        name = QLineEdit(cr.clean_name(self.settings.value(NAME_KEY, "")))
        name.setMaxLength(cr.NAME_MAX)
        name.setPlaceholderText(self._cast_rx_default())
        name.setAccessibleName(tr("set_cast_rx_name"))
        name_row = c.row(tr("set_cast_rx_name"), name, tr("set_cast_rx_name_hint"),
                         stretch_control=True)
        forget = QPushButton(tr("set_cast_rx_forget"))
        forget.setEnabled(bool(cr.read_allowed(self.settings.value(ALLOWED_KEY, ""))))

        def drop() -> None:
            self.settings.remove(ALLOWED_KEY)
            forget.setEnabled(False)
            log.info("cast receiver: the devices always let in forgotten")
        forget.clicked.connect(drop)
        forget_row = c.row(tr("set_cast_rx_allowed"), forget, tr("set_cast_rx_allowed_hint"))
        for row in (name_row, forget_row):
            c.shown_if(row, on.isChecked)
        on.toggled.connect(lambda _on: c.refresh())

        ctx.shown.add(on, self._cast_rx_on, ON_KEY)
        ctx.shown.add(name, lambda: cr.clean_name(self.settings.value(NAME_KEY, "")), NAME_KEY)

        def commit(put: Any, changed: set) -> None:
            if on.isChecked() != self._cast_rx_on():
                put(ON_KEY, "true" if on.isChecked() else "false")
            typed = cr.clean_name(name.text())
            if typed != cr.clean_name(self.settings.value(NAME_KEY, "")):
                put(NAME_KEY, typed)
            if changed & {ON_KEY, NAME_KEY}:
                self._cast_rx_apply()
        return commit
