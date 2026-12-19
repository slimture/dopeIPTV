"""A profile's Sport watches, against the active source's local guide.

One identity per match and start, independent of the source and of which
channel has a usable address. A booking is shared, but who asked for it,
and which reminders or bookings should not come back, stay in the profile.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import TYPE_CHECKING

from ..core import genres, num, optional_tools, privacy, safe_json, series_rules
from ..core.log import log
from ..core.recording import RecordingManager
from ..core.workers import run_async
from ..i18n import tr
from ..providers.client import M3UClient
from ..services.failover import Shown

if TYPE_CHECKING:
    from ..core import sport

_AHEAD = 7 * 86400
_TAKEN = "sport_taken"
_REMIND = "sport:"
_RECORD = "record:"
_JOB = "job:"


def _identity(event: sport.Event) -> str:
    from ..core import sport
    fields = sport.identity(event.entry)
    return hashlib.sha256(json.dumps(fields).encode("ascii")).hexdigest()[:32]


def _taken(settings, now: float) -> dict[str, int]:
    """A deliberate removal must survive a restart and a change of source.
    Event keys suppress rebooking. Only a separate job ID grants permission
    to extend that exact booking, never a replacement by another profile.
    Once the match starts there is nothing left to schedule."""
    try:
        saved = settings.value(_TAKEN, "")
        if not isinstance(saved, str) or not saved or len(saved) > 8192:
            return {}
        raw = safe_json.loads(saved)
    except (ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and len(k) <= 40
            and k.startswith((_REMIND, _RECORD, _JOB)) and type(v) is int and now < v <= now + _AHEAD}


def _find(client, guide, fallback, keep, watches, delay: int) -> list[sport.Event]:
    """Worker. No live_streams(), guide load, provider or portal request."""
    from ..core import sport, sport_watch
    now = time.time()
    rows = client.held_live()
    # M3U.live_url loads a missing playlist synchronously. Favourites can
    # outlive that playlist, so only consider channels it currently holds.
    if not rows and not isinstance(client, M3UClient):
        rows = fallback
    channels = (ch for ch in rows if isinstance(ch, dict) and series_rules.stream_key(ch)
                and not ch.get("_xs") and not ch.get("drm") and keep(ch))
    lo, hi = sport.window(now, delay, _AHEAD)
    hits = guide.airings_where(channels, lo, hi, genres.SPORT,
                               keep=lambda p: bool(sport_watch.matching(p, watches)))
    return sport.events(hits, now, delay, _AHEAD)


class _SportWatchMixin:
    def _sport_watch_changed(self) -> None:
        page = getattr(self, "_tv_page", None)
        home = getattr(page, "screens", {}).get("home")
        if hasattr(home, "sport_changed"):
            home.sport_changed()
        self._check_sport_watch()

    def _sport_allowed(self) -> bool:
        return (optional_tools.enabled(self.settings, "sport")
                and not privacy.withheld() and not privacy.keeping_nothing()
                and not self._profile_locked() and "live" not in self._load_off())

    def _sport_filter(self):
        if not self._profile_kids():
            return self._catalog_filter("live")
        # A category a child may see must already be known. A background
        # scan cannot ask a provider for it on the child's behalf.
        kids = self._kids_keep("live")
        known = kids.known.get("live")
        if not known or known[0] is not self.client:
            return lambda _ch: False
        kids.known = {"live": known}
        shown = Shown.of(self.overrides, self.channel_ov)
        return lambda ch: shown.keep(ch) and kids(ch)

    def _check_sport_watch(self) -> None:
        """On guide load, its regular check, switching profiles and edits."""
        if not self._sport_allowed():
            return
        from ..core import sport_watch
        prefs = sport_watch.load(self.settings)
        kids = self._profile_kids()
        watches = tuple(w for w in prefs.watches if w.remind or (w.record and not kids))
        guide = self.xmltv
        if not watches or not guide.is_loaded():
            return
        if getattr(self, "_sport_scanning", False):
            self._sport_scan_again = True
            return
        source = self._rec_source().get("source")
        if not source:
            return
        client, reminders = self.client, self.reminders
        profile = self._profile_gen
        delay = self._epg_delay_minutes() * 60
        grid = getattr(self, "_guide_grid", None)
        fallback = getattr(grid, "_all_channels", ()) or ()
        if not fallback and getattr(self, "mode", "") == "live":
            fallback = self._xs_own_rows(self.all_items)
        keep = self._sport_filter()
        self._sport_scanning = True
        self._sport_scan_again = False

        def done(events):
            self._sport_scanning = False
            if self._sport_scan_again:
                self._check_sport_watch()
                return
            if (not events or client is not self.client or guide is not self.xmltv
                    or reminders is not self.reminders or profile != self._profile_gen
                    or kids != self._profile_kids()
                    or not self._sport_allowed() or source != self._rec_source().get("source")
                    or delay != self._epg_delay_minutes() * 60 or prefs != sport_watch.load(self.settings)):
                return
            try:
                self._sport_schedule(events, prefs, source)
            except Exception as e:
                log.warning("Sport scheduling failed (%s)", type(e).__name__)

        run_async(self.pool, _find, done, lambda _e: done([]),
                  client, guide, fallback, keep, watches, delay)

    def _sport_schedule(self, events, prefs, source: str) -> None:
        from ..core import sport_watch
        now = time.time()
        settings = self._own(self.settings)
        taken = _taken(settings, now)
        left = {key: series_rules.MAX_PER_RULE - sum(i.startswith(key) for i in taken)
                for key in (_REMIND, _RECORD)}
        keep = self._sport_filter()
        rec = self.rec
        recording = not self._profile_kids() and any(w.record for w in prefs.watches)
        if recording:
            from . import rec_showings
            rec.refresh_shared()
            accounts, limit = rec_showings.capacity(self, source)
        ready = None
        added = reminded = blocked = 0
        for event in events:
            if event.start <= now or event.stop > now + _AHEAD + 86400:
                continue
            choices = [event.for_channel(i) for i, ch in enumerate(event.channels)
                       if keep(ch) and not ch.get("drm")]
            if not choices:
                continue
            event = choices[0]
            key = _identity(event)
            matches = sport_watch.matching(event.entry, prefs.watches)
            title = tr("sport_hidden") if prefs.spoilers else event.label
            if (any(w.remind for w in matches) and left[_REMIND] > 0
                    and _REMIND + key not in taken
                    and not any(self.reminders.has(c.channel["stream_id"], c.start) for c in choices)):
                self.reminders.add(event.channel, title, event.start, rule=_REMIND + key, stop=event.stop)
                reminded += 1
                left[_REMIND] -= 1
                taken[_REMIND + key] = int(event.start)
            rules = [w for w in matches if w.record]
            if not recording or not rules:
                continue
            if _RECORD + key in taken:
                if any(w.extend for w in rules):
                    self._sport_extend(choices, source, key, taken, accounts, limit, now)
                continue
            if left[_RECORD] <= 0 or event.start < now + series_rules.LEAD_S:
                continue
            if any(j.get("sport_id") == key for j in rec.jobs):
                continue
            if ready is None:
                ready = bool((rec.recorder()[1] or getattr(rec, "open_shared", None) is not None)
                             and not rec.total_cap_exceeded())
            if not ready:
                blocked += 1
                continue
            booked = self._sport_book(choices, title, rules, key, source, accounts, limit, now)
            if booked:
                taken[_RECORD + key] = int(event.start)
                taken[_JOB + booked] = int(event.start)
                left[_RECORD] -= 1
                added += 1
            elif booked is not None:
                blocked += 1
        if added or reminded:
            settings.setValue(_TAKEN, json.dumps(taken))
            self._flash_status(tr("sport_watch_scheduled", reminders=reminded, recordings=added))
        if blocked:
            self._flash_status(tr("sport_watch_blocked", n=blocked))

    def _sport_book(self, choices, title, rules, key, source, accounts, limit, now) -> str | None:
        """The job ID, None if already covered, or an empty string if blocked."""
        from ..core.rec_conflicts import room
        before, after = series_rules.padding(self.settings)
        extra = max(w.extra for w in rules)
        jobs = self.rec.jobs
        for event in choices:
            ch = event.channel
            stream_key = series_rules.stream_key(ch)
            airing = series_rules.Airing(key, ch, stream_key, event.label,
                                         event.start, event.stop, source=source)
            if not series_rules.plan([airing], jobs, [], now):
                return None
        for event in choices:
            ch = event.channel
            start, stop = series_rules.padded(event.start, event.stop, before, after + extra, now)
            if not room(jobs, {"source": source}, accounts, limit, start, stop):
                continue
            url, fields = self._scheduled_address(ch)
            if not url and RecordingManager.LATER not in fields:
                continue
            fields.update(stream_key=series_rules.stream_key(ch), prog_start=event.start,
                          prog_stop=event.stop, sport_id=key, sport_extra=extra,
                          sport_extend=any(w.extend for w in rules))
            job = self.rec.add_job(url, title, start, stop, channel=self.channel_display_name(ch),
                                   icon=ch.get("stream_icon"), extra=fields)
            return job["id"]
        return ""

    def _sport_extend(self, choices, source, key, taken, accounts, limit, now) -> None:
        """Only this profile's booking, on the channel that was booked."""
        from ..core.rec_conflicts import room
        for job in self.rec.jobs:
            if (job.get("sport_id") != key or job.get("source") != source
                    or taken.get(_JOB + str(job.get("id"))) != taken[_RECORD + key]
                    or job.get("sport_extend") is not True or job.get("status") != "scheduled"
                    or num.number(job.get("start"), 0) <= now):
                continue
            for event in choices:
                old = num.number(job.get("prog_stop"))
                end = num.number(job.get("stop"))
                if (old is not None and end is not None and event.stop > old
                        and job.get("prog_start") == event.start
                        and job.get("stream_key") == series_rules.stream_key(event.channel)
                        and room(self.rec.jobs, job, accounts, limit, end, end + event.stop - old)):
                    self.rec.extend_sport(job, event.stop)
            break
