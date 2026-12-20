"""Plan changes to future bookings with the desktop's cached guides only.

All provider work here is local. One search shares each guide read between
the conflicts and releases it before trying the next source. The UI thread
checks consent, the guide revision, source and visibility, priority, jobs
and capacity again when taking a result.
"""
from __future__ import annotations

import time
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass, field, replace

from ..core import (
    privacy, rec_archive, rec_conflicts as conflicts, rec_priority,
    rec_target, series_rules as sr, source_load,
)
from ..core.optional_tools import enabled
from ..i18n import tr
from ..services import search_sources
from .qt_i18n import format_when

SHOWING = "rec_auto_showing"
SOURCE = "rec_auto_source"
ARCHIVE = "rec_auto_archive"
OPTIONS = (SHOWING, SOURCE, ARCHIVE)


def choices(win) -> tuple[str, ...]:
    read = getattr(getattr(win, "settings", None), "value", None)
    if not callable(read):
        return ()
    return tuple(k for k in OPTIONS if str(read(k, "false")).lower() == "true")


def allowed(win) -> bool:
    return (enabled(win.settings, "recording")
            and not privacy.withheld() and not privacy.keeping_nothing()
            and not win._profile_kids() and not win._profile_locked()
            and not getattr(win.client, "offline", False) and "live" not in win._load_off())


def capacity(win, source: str) -> tuple[dict, int]:
    accounts = win._conn_accounts()
    cap = win._conn_cap(accounts.get(source, source)) or 1
    if stamp(win, source):
        accounts = rec_target.accounts(win.playlist_store.playlists())
    if cap > 1 and not win._rec_more(source):
        cap = 1
    # The cache only. Never wake a box for the sake of showing a suggestion.
    state = win._tuner_cache().state(source)
    if state is not None and state.tuners:
        cap = min(cap, state.tuners)
    return accounts, max(1, cap)


def stamp(win, source: str) -> str:
    store = getattr(win, "playlist_store", None)
    if store is None or not source or getattr(win, "_hs_paired", lambda: None)():
        return ""
    playlist = store.get(source)
    return rec_target.stamp(playlist) if playlist and playlist.get("password") else ""


def _plans(win, source: str) -> list[search_sources.Plan]:
    accounts = rec_target.accounts(win.playlist_store.playlists())
    if source not in accounts:
        return []
    plans = []
    for plan in win._xs_plans():
        pid = plan.source.id
        if (pid not in accounts or accounts[pid] == accounts[source]
                or plan.source.kind != "xtream" or plan.client is not None or plan.kids
                or "live" not in plan.shown or "live" in source_load.of_playlist(plan.playlist)
                or not stamp(win, pid)):
            continue
        plans.append(replace(plan, playlist=deepcopy(dict(plan.playlist))))
    return plans


def _cached(plan: search_sources.Plan) -> conflicts.Guide | None:
    from ..providers.client import make_client
    from ..providers.epg import XmltvGuide, epg_cache_path

    client = make_client(dict(plan.playlist))
    channels = client.held_live()
    if not channels:
        return None
    guide = XmltvGuide(client, cache_path=epg_cache_path(plan.source.id), local_file=plan.local_file)
    if not guide.load_cached():
        return None
    return conflicts.Guide(plan.source.id, channels, guide.programmes_in,
                           plan.shown["live"].keep, plan.guide_delay * 60)


@dataclass
class Request:
    job: dict
    rule: dict | None
    # A connection shortage can prevent the series planner from creating
    # the job in the first place. Such a request has an airing to book.
    pending: sr.Airing | None = None
    original: dict = field(init=False)

    def __post_init__(self) -> None:
        self.original = deepcopy(self.job)
        if self.rule:
            self.rule = deepcopy(self.rule)


@dataclass
class Matches:
    airings: list[conflicts.Showing] = field(default_factory=list)
    archive: rec_archive.Candidate | None = None


@dataclass(frozen=True)
class Option:
    start: float
    stop: float
    name: str
    source: str
    label: str
    airing: conflicts.Showing | None = None
    archive: rec_archive.Candidate | None = None


class Search:
    def __init__(self, win, requests: list[Request], *, automatic: bool) -> None:
        self.requests = requests
        self.client, self.guide, self.rec = win.client, win.xmltv, win.rec
        self.automatic = automatic
        self.options = choices(win) if automatic else OPTIONS
        self.store = win.series_rules
        self.profile = win._profile_gen
        self.revision = getattr(self.guide, "revision", None)
        self.shift = win._epg_delay_minutes() * 60
        self.source = requests[0].job["source"]
        self.target = stamp(win, self.source)
        self.keep = win._catalog_filter("live")
        self.taken = self.store.taken() if any(r.rule for r in requests) else None
        self.plans = (_plans(win, self.source) if self.target and SOURCE in self.options
                      and any(r.job.get("source_kind") == "xtream" and
                              (not r.rule or r.rule.get("scope") == sr.ANY) for r in requests) else [])
        self.visibility = self._visibility(win)

    def _visibility(self, win) -> tuple:
        return win._sa_result_key() if self.target else ()

    def current(self, win) -> bool:
        return (win.client is self.client and win.xmltv is self.guide and win.rec is self.rec
                and win.series_rules is self.store and self.profile == win._profile_gen
                and allowed(win) and self.guide.is_loaded() and not getattr(self.rec, "_shut", False)
                and self.revision == getattr(self.guide, "revision", None)
                and self.source == win._rec_source().get("source")
                and self.target == stamp(win, self.source)
                and self.shift == win._epg_delay_minutes() * 60
                and (not self.automatic or self.options == choices(win))
                and self.visibility == self._visibility(win))

    def run(self) -> list[Matches]:
        """Worker. In particular no live_streams(), ensure_loaded() or URL lookup."""
        channels = self.client.held_live()
        programmes = self.guide.programmes_in
        now = time.time()
        results = []
        for req in self.requests:
            job = req.original
            match = Matches()
            if SHOWING in self.options:
                match.airings = conflicts.find(job, channels, programmes, self.keep, now,
                                               self.shift, req.rule, self.taken if req.rule else ())
            if self.target and ARCHIVE in self.options:
                match.archive = rec_archive.find(job, channels, programmes, self.keep, now,
                                                 self.shift, req.rule)
            results.append(match)
        for plan in self.plans:
            try:
                other = _cached(plan)
                if other is None:
                    continue
                for req, match in zip(self.requests, results, strict=True):
                    match.airings.extend(conflicts.find(
                        req.original, channels, programmes, self.keep, now, self.shift,
                        req.rule, other=other)[:conflicts.MOST])
                del other
            except Exception:
                # A damaged or missing cache cannot displace a local showing.
                continue
        return results

    def valid(self, win, req: Request) -> bool:
        job, rule = req.job, req.rule
        now = time.time()
        if (job != req.original or not conflicts.movable(job, self.source, now)
                or job.get("auto_target") and job["auto_target"] != self.target
                or job.get("rule") and (not rule or rule != self.store.get(job["rule"]))):
            return False
        if rule and self.taken != self.store.taken():
            return False
        if self.automatic:
            accounts, limit = capacity(win, self.source)
            if (not self.target or self.source not in accounts or job.get("source_kind") != "xtream"
                    or rec_target.guarded(job)
                    or job["start"] <= now + sr.LEAD_S
                    or not conflicts.displaced(self.rec.jobs, job, accounts, limit)):
                return False
        if req.pending:
            return self._wanted(win, req, now)
        return any(j is job for j in self.rec.jobs)

    def _wanted(self, win, req: Request, now: float) -> bool:
        """A rule still needs this episode, even after another result was taken."""
        rule = req.rule
        if (not rule or not req.pending or sr.action(rule) != sr.RECORD
                or not sr.matches(rule, req.pending.title)):
            return False
        jobs = self.rec.jobs
        wanted = sr.only_new([req.pending], [rule], self.store.had(jobs))
        wide = [rule["id"]] if rule["kind"] == sr.WORD and rule["scope"] == sr.ANY else []
        taken = sr.taken_for(self.store.taken(), {rule["id"]}, legacy=True)
        return bool(sr.plan(wanted, jobs, taken, now, *sr.padding(win.settings), wide=wide))

    def free(self, win, req: Request, match: Matches) -> list[Option]:
        """UI thread, after a fresh look at both recorders' jobs."""
        job = req.job
        now = time.time()
        accounts, limit = capacity(win, self.source)
        guarded = bool(self.automatic or job.get("auto_target"))
        plans = {p.source.id: p for p in self.plans}
        keep = win._catalog_filter("live")
        out = []
        for item in match.airings:
            pid = item.source or self.source
            ch = item.channel
            if guarded or item.source:
                sid = sr.stream_key(ch)
                if (pid not in accounts or not sid.isascii() or not sid.isdigit() or len(sid) > 20):
                    continue
            if pid == self.source:
                if not keep(ch):
                    continue
                name = win._series_channel_name(ch)
                label = name
            else:
                plan = plans[pid]
                if (pid not in accounts or self.source not in accounts
                        or accounts[pid] == accounts[self.source] or not plan.shown["live"].keep(ch)):
                    continue
                name = plan.shown["live"].titles.get(sr.stream_key(ch)) or str(ch.get("name") or "?")
                label = f"{plan.playlist.get('name') or tr('rec_other_source')} · {name}"
            if (item.start > now + sr.LEAD_S and not conflicts.duplicate(self.rec.jobs, job, item)
                    and conflicts.room(self.rec.jobs, job, accounts, 1 if guarded or item.source else limit,
                                       item.start, item.stop, target=pid)):
                out.append(Option(item.start, item.stop, name, pid, label, airing=item))
                if self.automatic or len(out) >= conflicts.MOST:
                    break
        archive = match.archive
        if archive and self.source in accounts and keep(archive.channel):
            depth = getattr(win, "_effective_ts_minutes", None)
            if callable(depth):
                archive = archive.limited(depth(archive.channel))
            if archive:
                slot = rec_archive.slot(self.rec.jobs, job, archive, accounts, now)
                if slot:
                    name = win._series_channel_name(archive.channel)
                    out.append(Option(*slot, name, self.source, tr("rec_archive"), archive=archive))
        return out

    def commit(self, win, req: Request, result: Matches, selected: Option | None = None) -> bool:
        """Reserve against the latest shared jobs under the recorder's reentrant lock."""
        claims = self.rec.claims
        with (claims.jobs_lock() if claims is not None else nullcontext(True)) as go:
            # The live recorder may proceed after a lock timeout. Optional
            # moves can always wait for the next guide check instead.
            if not go or claims is not None and getattr(claims, "_jobs_fd", None) is None:
                return False
            self.rec.refresh_shared()
            if not self.current(win) or not self.valid(win, req):
                return False
            free = self.free(win, req, result)
            if not free or selected is not None and selected not in free:
                return False
            return self._apply(win, req, selected or free[0])

    def _apply(self, win, req: Request, selected: Option) -> bool:
        """One verified slot. Move a job in place or add a missed series airing."""
        job, rule, item = req.job, req.rule, selected.airing
        target = selected.source
        binding = self.target if self.automatic or selected.archive or job.get("auto_target") else ""
        if target != self.source:
            binding = stamp(win, target)
            if not binding:
                return False
        if req.pending:
            if not self._add(req, selected, binding):
                return False
            self.store.remember([sr.Plan(req.pending, job["start"], job["stop"])])
        elif selected.archive:
            if not rec_archive.schedule(self.rec, job, selected.archive, capacity(win, self.source)[0],
                                        time.time(), auto_target=binding):
                return False
        elif not item or not self.rec.move_showing(
                job, source=self.source, stream_id=item.channel["stream_id"], channel=selected.name,
                icon="" if item.source else item.channel.get("stream_icon") or "",
                start=item.start, stop=item.stop,
                prog_start=item.prog_start, prog_stop=item.prog_stop,
                target=item.source, auto_target=binding):
            return False
        if rule and item and not item.source:
            airing = sr.Airing(rule["id"], item.channel, sr.stream_key(item.channel), job["title"],
                               item.prog_start, item.prog_stop, source=self.source)
            self.store.remember([sr.Plan(airing, item.start, item.stop)])
        if rule:
            self.taken = self.store.taken()
        when = format_when(selected.start)
        if self.automatic or target != self.source or selected.archive:
            win._flash_status(tr("rec_auto_moved", source=selected.label, when=when))
        else:
            win._flash_status(tr("rec_scheduled_for", title=job["title"], when=when))
        return True

    def _add(self, req: Request, selected: Option, binding: str) -> bool:
        rec, job, item = self.rec, req.job, selected.airing
        if (not binding or not rec.recorder()[1] and getattr(rec, "open_shared", None) is None
                or rec.total_cap_exceeded()):
            return False
        extra = dict(job, source=selected.source, auto_target=binding)
        if item:
            ch = item.channel
            extra.update(stream_key=sr.stream_key(ch), prog_start=item.prog_start,
                         prog_stop=item.prog_stop,
                         url_later={"source": selected.source, "stream_id": ch["stream_id"]})
        elif selected.archive:
            ch = selected.archive.channel
            extra.update(url_later=rec_archive.later(selected.archive))
        else:
            return False
        rec.add_job("", job["title"], selected.start, selected.stop, channel=selected.name,
                    icon="" if item and item.source else ch.get("stream_icon") or "", extra=extra)
        return True


def pending(win, airing: sr.Airing) -> Request | None:
    rule = win.series_rules.get(airing.rule)
    if not rule or not airing.source or airing.source != win._rec_source().get("source"):
        return None
    start, stop = sr.padded(airing.start, airing.stop, *sr.padding(win.settings), time.time())
    job = dict(win._rec_source(), status="scheduled", title=airing.title, rule=airing.rule,
               start=start, stop=stop, prog_start=airing.start, prog_stop=airing.stop,
               stream_key=airing.key, episode=airing.episode, priority=rec_priority.of(rule))
    return Request(job, rule, airing)
