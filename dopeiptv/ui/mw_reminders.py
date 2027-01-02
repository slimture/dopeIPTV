"""Programme-reminder mixin for MainWindow.

Set a reminder on a future EPG entry, review the list, and fire a "watch now"
prompt when one comes due. Split out of main_window.py to keep the core window
smaller; every method operates on MainWindow state (self.reminders,
self.switch_mode, self.play_live_channel, ...) through the mixin, so behaviour
is identical to when these lived on MainWindow directly.

The other sources' reminders (set from the Search page) fire too, whichever
source is in use; Watch now plays their channel from their own source.
"""
from __future__ import annotations

import time

from ..core import genres, privacy, source_load
from ..core.log import log
from ..i18n import tr


def reminder_title(window, row: dict) -> str:
    """The current profile's spoiler choice applies to earlier reminders too."""
    if str(row.get("rule") or "").startswith("sport:"):
        from ..core import sport_watch
        if sport_watch.load(window.settings).spoilers:
            return tr("sport_hidden")
    return row.get("title") or (row.get("ch") or {}).get("name") or ""


class _RemindersMixin:
    """MainWindow mixin: the reminders menu and firing a reminder when a programme starts."""
    def _add_reminder(self, ch: dict, p: dict, *, sport: bool = False) -> None:
        """Set an EPG reminder for a future programme."""
        title = p.get("title")
        # Spoiler-free Sport entries deliberately omit genre and all metadata.
        if sport or genres.genre_of_entry(p) == genres.SPORT:
            from ..core import sport_watch
            if sport_watch.load(self.settings).spoilers:
                title = tr("sport_hidden")
            self.reminders.add(ch, title, p.get("start_timestamp"), rule="sport:manual",
                               stop=p.get("stop_timestamp"))
        else:
            self.reminders.add(ch, title, p.get("start_timestamp"), stop=p.get("stop_timestamp"))
        self._show_toast(tr("reminder_set", title=title or ch.get("name") or ""), 4000)

    def _offer_upcoming_actions(self, it) -> None:
        """A channel that isn't broadcasting yet (HTTP 407): offer to remind
        the user, record open-ended until it ends, or schedule a recording with
        a chosen time. Shown from the failed-playback path and the middle
        column's right-click menu."""
        if not it or it.get("stream_id") is None:
            return
        # The user can silence this automatic prompt (resettable in Settings >
        # Playback). The right-click channel menu still offers the same actions.
        if self.settings.value("hide_upcoming_prompt", "false") == "true":
            return
        idx = self._choice_dialog(
            tr("upcoming_title"),
            tr("upcoming_body", channel=it.get("name") or ""),
            [(tr("upcoming_remind"), "primary"),
             (tr("upcoming_record_stop"), "normal"),
             (tr("upcoming_schedule"), "normal"),
             (tr("common_cancel"), "normal")],
            dont_ask_setting="hide_upcoming_prompt")
        if idx == 0:
            self._remind_upcoming(it)
        elif idx == 1:
            self._record_now(it, None)
        elif idx == 2:
            self._schedule_recording(it)

    def _remind_upcoming(self, it) -> None:
        """Set a reminder for the next programme on a not-yet-live channel,
        looking its start time up from the short EPG."""
        from ..core.workers import run_async
        from ..providers.client import b64
        sid = it.get("stream_id")
        if sid is None:
            return

        client, kept = self.client, self.reminders

        def work():
            return client.short_epg(sid, limit=4)

        def done(epg):
            if self.reminders is not kept:
                return                  # another source's or profile's by now
            now = time.time()
            for e in (epg or []):
                try:
                    st = int(e.get("start_timestamp") or 0)
                except (TypeError, ValueError):
                    st = 0
                if st and st >= now - 600:
                    self._add_reminder(
                        it, {"title": b64(e.get("title")) or it.get("name"),
                             "start_timestamp": st})
                    return
            self._show_toast(tr("upcoming_no_epg"), 4000)

        run_async(self.pool, work, done,
                  lambda _e: self._show_toast(tr("upcoming_no_epg"), 4000))

    def _open_reminders(self) -> None:
        from .reminders import RemindersDialog
        d = RemindersDialog(self)
        d.exec()
        d.deleteLater()     # closed: not kept for the session (docs/PERFORMANCE.md)

    def _sport_reminder_allowed(self, row: dict) -> bool:
        if not str(row.get("rule") or "").startswith("sport:"):
            return True
        if privacy.withheld() or privacy.keeping_nothing():
            return False
        ch = row.get("ch") or {}
        pl = row.get("_source")
        if not pl:
            return "live" not in self._load_off() and self._sport_filter()(ch)
        if source_load.LIVE in source_load.of_playlist(pl):
            return False
        if self._profile_kids():
            return self._other_source_listed(pl, ch)
        from ..core.stores import CategoryOverrides, ChannelOverrides
        from ..services.failover import Shown
        pid = pl["id"]
        return Shown.of(CategoryOverrides(self.settings, f"category_overrides_{pid}"),
                        ChannelOverrides(self.settings, f"channel_overrides_{pid}"),
                        not self.parental.session_unlocked).keep(ch)

    def _check_reminders(self) -> None:
        if self._profile_locked():
            return
        now = int(time.time())
        due = list(self.reminders.due(now)) + self._other_sources_due(now)
        due = [r for r in due if self._sport_reminder_allowed(r)]
        if not due:
            return
        if len(due) == 1:
            self._fire_reminder(due[0])
        else:
            self._fire_reminders(due)

    def _other_sources_due(self, now: int) -> list:
        """The reminders of the other sources that are due now - set from
        the Search page, they fire whichever source is in use; each knows
        its source (``_source``), whose channel Watch now plays."""
        store = getattr(self, "playlist_store", None)
        if store is None:
            return []
        from ..services.reminders import ReminderStore
        out = []
        try:
            for pl in store.playlists():
                pid = pl.get("id")
                if not pid or pid == store.active_id:
                    continue
                for r in ReminderStore(self._own(self.settings), pid).due(now):
                    out.append(dict(r, _source=dict(pl)))
        except Exception:
            log.debug("reminders: the other sources' were not read", exc_info=True)
        return out

    def _watch_reminded(self, r: dict) -> None:
        """Watch now: the reminder's channel - from its own source when that
        is not the one in use (the Search page's way: no switch)."""
        ch = r.get("ch") or {}
        if ch.get("stream_id") is None:
            return
        pl = r.get("_source")
        if isinstance(pl, dict) and hasattr(self, "_play_channel_elsewhere"):
            self._play_channel_elsewhere(pl, dict(ch))
            return
        self.switch_mode("live")
        self.play_live_channel(ch)

    def _fire_reminder(self, r: dict) -> None:
        ch = r.get("ch") or {}
        title = reminder_title(self, r)
        store = self.reminders
        idx = self._choice_dialog(
            tr("reminder_now_title"),
            tr("reminder_now_body", title=title,
               channel=ch.get("name") or ""),
            [(tr("reminder_watch_now"), "primary"),
             (tr("common_dismiss"), "normal")])
        if idx == 0 and store is self.reminders and self._sport_reminder_allowed(r):
            self._watch_reminded(r)

    def _fire_reminders(self, due: list) -> None:
        """Several reminders came due at once: one dialog listing them, each a
        button that tunes that channel - instead of stacked pop-ups."""
        options = []
        store = self.reminders
        for r in due:
            t = reminder_title(self, r) or "?"
            options.append((tr("reminder_watch_named", title=t), "primary"))
        options.append((tr("common_dismiss"), "normal"))
        idx = self._choice_dialog(
            tr("reminder_now_title"),
            tr("reminder_multi_body", n=len(due)), options)
        if (idx is not None and 0 <= idx < len(due) and store is self.reminders
                and self._sport_reminder_allowed(due[idx])):
            self._watch_reminded(due[idx])
