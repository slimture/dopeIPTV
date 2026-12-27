"""Sport actions always belong to one channel and its adjusted guide entry."""
from __future__ import annotations

import time

from PyQt6.QtWidgets import QMenu

from ..core import sport_watch
from ..i18n import tr
from . import message_box
from .sport_list import hhmm
from .widgets import submenu


def _label(event) -> str:
    name = str(event.channel.get("name") or "?").replace("&", "&&")
    return f"{name} · {hhmm(event.start)}–{hhmm(event.stop)}"


def _actions(grid, menu: QMenu, group, event) -> None:
    w = grid.window
    ch = event.channel
    sid = ch.get("stream_id")
    hidden = grid.sport_controls.prefs.spoilers
    # Revealing the row is temporary. A saved reminder or job stays neutral.
    entry = sport_watch.hidden_entry(event.entry, tr("sport_hidden")) if hidden else event.entry

    def current() -> bool:
        return (grid.sport_controls.can_save() and grid._sport_current(group, ch)
                and event.stop > time.time())

    def adult() -> bool:
        return current() and not getattr(w, "_profile_kids", lambda: False)()

    def extra() -> None:
        if not adult():
            return
        minutes, ok = message_box.get_int(grid, tr("sport_later_end"),
                                          tr("sport_extra") + "\n" + tr("sport_extra_hint"),
                                          15, 1, 120)
        if ok and adult():
            w._record_programme(ch, entry, event.start, event.stop, extra=minutes)

    menu.addAction(tr("epg_play_channel"), lambda: grid._sport_current(group, ch) and grid._tune(ch))
    if sid is None or not grid.sport_controls.can_save():
        return
    kids = getattr(w, "_profile_kids", lambda: False)()
    if not kids:
        menu.addAction(tr("rec_record_programme"), lambda: adult() and grid._record(ch, entry))
        menu.addAction(tr("sport_later_end"), extra)
        box = getattr(w, "_box_record_action", None)
        if box is not None:
            # Keep the box callback behind the same validity check as a local job.
            box_menu = QMenu(menu)
            box(box_menu, ch, entry["title"], event.start, event.stop)
            for act in box_menu.actions():
                menu.addAction(act.text(), lambda _checked=False, a=act: adult() and a.trigger())
        if not hidden and hasattr(w, "_record_series"):
            # The shared editor offers recording even if opened on Remind.
            menu.addAction(tr("series_record_menu"),
                           lambda: adult() and grid._record_series(ch, entry))
            menu.addAction(tr("series_remind_menu"),
                           lambda: adult() and grid._record_series(ch, entry, remind=True))
    if event.start > time.time() and getattr(w, "reminders", None) is not None:
        if w.reminders.has(sid, event.start):
            menu.addAction(tr("reminder_remove"),
                           lambda: current() and w.reminders.remove(sid, event.start))
        else:
            menu.addAction(tr("reminder_add"), lambda: current() and event.start > time.time()
                           and w._add_reminder(ch, entry, sport=True))


def fill(grid, menu: QMenu, event) -> None:
    model = grid.sport_list.model_

    def reveal() -> None:
        if grid._sport_current(event, event.channel):
            model.revealed = event if model.hidden(event) else None
            model.tick(time.time())

    if model.spoilers:
        menu.addAction(tr("sport_reveal") if model.hidden(event) else tr("sport_conceal"), reveal)
        menu.addSeparator()
    if len(event.channels) > 1:
        channels = submenu(menu, tr("sport_channels", count=len(event.channels)))
        for index in range(len(event.channels)):
            airing = event.for_channel(index)
            if grid._sport_current(event, airing.channel):
                _actions(grid, submenu(channels, _label(airing)), event, airing)
    menu.addAction(_label(event)).setEnabled(False)
    _actions(grid, menu, event, event)
    menu.addSeparator()
    controls = grid.sport_controls
    if controls.can_save() and controls.follow.isEnabled():
        title = "" if model.spoilers else event.title
        menu.addAction(tr("sport_follow"),
                       lambda: grid._sport_current(event, event.channel) and controls.edit(-1, title))
