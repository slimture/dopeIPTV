"""Sport on TV Home. All choices use the remote's own question dialog.

The shelf reads the current profile on the GUI thread. Its worker uses the
snapshot only. Once the remote has answered, check the source, the profile,
the channel restrictions and the clock again before acting.
"""

from __future__ import annotations

import time

from ..core import optional_tools, privacy, sport, sport_watch
from ..core.profiles import adult_item
from ..i18n import tr
from .sport_list import channel_words, hhmm


def preferences(window) -> sport_watch.Preferences:
    settings = getattr(window, "settings", None)
    if not optional_tools.enabled(settings, "sport"):
        return sport_watch.Preferences()
    return sport_watch.load(settings)


def shelf_events(airings, now: float, delay: int, prefs: sport_watch.Preferences,
                 most: int) -> list[sport.Event]:
    """Following comes first, before the shelf's limit. Within each group
    keep the guide's ordering, including on-air before future matches."""
    events = sport.events(airings, now, delay, most=len(airings) if prefs.watches else most)
    if prefs.watches:
        events.sort(key=lambda ev: not sport_watch.matching(ev.entry, prefs.watches))
    return events[:most]


def label(ev: sport.Event, prefs: sport_watch.Preferences) -> str:
    matches = sport_watch.matching(ev.entry, prefs.watches)
    name = ev.label
    if prefs.spoilers:
        name = matches[0].term if matches else tr("sport_hidden")
    return f"★ {name}" if matches else name


def line(ev: sport.Event, now: float) -> str:
    span = f"{hhmm(ev.start)}–{hhmm(ev.stop)}"
    if sport.section_of(ev, now) == sport.TOMORROW:
        span = tr("sa_tomorrow_at", span=span)
    return f"{span}  {channel_words(ev)}"


def channel_filter(window):
    """Use only the loaded categories for children, also on the worker."""
    get = getattr(window, "_sport_filter", None)
    keep = get() if get is not None else window._catalog_filter("live")
    kids = getattr(window, "_profile_kids", lambda: False)()
    return lambda ch: keep(ch) and not (kids and adult_item(ch))


def allowed(window, ev: sport.Event) -> bool:
    return all(map(channel_filter(window), ev.channels))


def _choose(window, ev: sport.Event, title: str, now: float, current) -> sport.Event | None:
    """Four channels at a time so the last choice also fits on screen."""
    channels = [ev.for_channel(i) for i in range(len(ev.channels))]
    channels = [one for one in channels if one.stop > now]
    if len(channels) <= 1:
        return channels[0] if channels else None
    start, size = 0, 4
    while current():
        rows = channels[start:start + size]
        options = [(line(one, now), "normal") for one in rows]
        if start + size < len(channels):
            options.append((tr("tv_sport_next"), "normal"))
        if start:
            options.append((tr("tv_sport_previous"), "normal"))
        idx = window._tv_ask(tr("sport_channels", count=len(channels)), title, options)
        if idx is None:
            return None
        if idx < len(rows):
            return rows[idx]
        start += size if idx == len(rows) and start + size < len(channels) else -size
    return None


def _can_save() -> bool:
    return not (privacy.private() or privacy.withheld() or privacy.keeping_nothing())


def activate(window, ev: sport.Event, prefs: sport_watch.Preferences, current) -> None:
    """OK tunes live events only. Later events offer explicit one-off actions
    on the selected airing, with that airing's adjusted end, never a tune."""
    now = time.time()
    if not current():
        return
    if all(ev.for_channel(i).stop <= now for i in range(len(ev.channels))):
        window._tv_tell(tr("genre_sport"), tr("tv_sport_ended"))
        return
    title = " ".join(label(ev, prefs).split())[:120]
    one = _choose(window, ev, title, now, current)
    if one is None or not current() or one.stop <= time.time():
        return
    if one.on_now(now):
        window._tv_play_channel(one.channel, None)
        return
    ch, start, stop = one.channel, one.start, one.stop
    entry = sport_watch.hidden_entry(one.entry, title) if prefs.spoilers else one.entry
    reminders = getattr(window, "reminders", None)
    can_save = _can_save()
    can_remind = reminders is not None and can_save
    kids = getattr(window, "_profile_kids", lambda: False)()
    choices = []
    if can_remind:
        remove = reminders.has(ch["stream_id"], start)
        choices.append("reminder_remove" if remove else "reminder_add")
    if can_save and not kids and hasattr(window, "_record_programme"):
        choices.append("tv_sport_record")
    choices.append("common_cancel")
    idx = window._tv_ask(title, line(one, now), [(tr(k), "normal") for k in choices])
    if idx is None or not current() or start <= time.time() or not _can_save():
        return
    choice = choices[idx]
    if choice == "tv_sport_record" and not getattr(window, "_profile_kids", lambda: False)():
        window._record_programme(ch, {"title": entry.get("title")}, start, stop)
    elif can_remind and reminders is window.reminders:
        if choice == "reminder_remove":
            reminders.remove(ch["stream_id"], start)
        elif choice == "reminder_add" and not reminders.has(ch["stream_id"], start):
            window._add_reminder(ch, entry, sport=True)
