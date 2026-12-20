"""The paired server's TV schedule. Separate from profile-owned channels.

Only the guide is asked for while browsing. Join and every programme
change check it afresh before handing one slot to the loopback relay.
"""
from __future__ import annotations

import time

from ..core import privacy
from ..core.workers import run_async
from ..i18n import tr

LOOK_S = 60


class VirtualServer:
    _virtual_server_gen = 0
    _virtual_joining = None
    _virtual_remote_key = None
    _virtual_remote = ()
    _virtual_asked = 0.0
    _virtual_pending = None
    _virtual_notice = ""

    def _virtual_server_reset(self) -> None:
        """A pairing (even a new key for the same device) and the rights
        under which the guide was read must last through the whole play."""
        self._virtual_server_gen += 1
        self._virtual_remote_key = self._virtual_joining = self._virtual_pending = None
        self._virtual_remote = ()
        self._virtual_notice = ""
        last = getattr(self, "_last_playback", None) or {}
        if (getattr(self, "_playing_group", None) == "virtual"
                and "_slot" in (last.get("item") or {})):
            self.player.stop_btn.click()

    def _virtual_paired(self):
        if not self._virtual_allowed() or privacy.private():
            return None
        paired = getattr(self, "_hs_paired", lambda: None)()
        if paired is not None and not paired.kids and paired.may("watch"):
            return paired
        return None

    def _virtual_server_rows(self, *, force=False):
        """Called only from the open guide or TV Home. Their refresh timers
        pick up the answer, including an empty one from an older server."""
        paired = self._virtual_paired()
        key = (getattr(self, "_profile_gen", 0), paired) if paired else None
        if key != self._virtual_remote_key:
            self._virtual_remote_key = key
            self._virtual_remote = ()
            self._virtual_notice = ""
            self._virtual_pending = None
            self._virtual_asked = 0.0
        if paired is None:
            return []
        now = time.time()
        rows = [c for c in self._virtual_remote if c.guide(now)]
        expired = len(rows) < len(self._virtual_remote)
        if self._virtual_pending or (not force and not expired and self._virtual_asked
                                     and 0 <= now - self._virtual_asked < LOOK_S):
            return rows

        from ..core import server_link as sl
        ticket = self._virtual_pending = object()
        if not rows:
            self._virtual_notice = tr("hs_finding")

        def work():
            try:
                return sl.virtual_channels(paired)
            except sl.LinkError as err:
                return [] if err.code == sl.NOT_FOUND else None

        def done(got):
            if self._virtual_pending is not ticket:
                return
            self._virtual_pending = None
            if (self._virtual_paired() != paired or key[0] != getattr(self, "_profile_gen", 0)):
                return
            self._virtual_asked = time.time()
            self._virtual_remote = tuple(got or ())
            self._virtual_notice = (tr("virtual_server_error") if got is None else
                                    "" if got else tr("virtual_server_empty"))

        run_async(self.pool, work, done, lambda _e: done(None))
        return rows

    def _virtual_server_tune(self, uid: str, previous=None) -> None:
        """A late answer must not start a programme after Stop or a switch."""
        paired = self._virtual_paired()
        if (paired is None or not uid.startswith(f"server:{paired.sid}:")
                or self.player is None):
            if previous is not None and self.player is not None:
                self.player.stop_btn.click()
            self._virtual_say(tr("virtual_failed"))
            return
        from ..core import server_link as sl
        ticket = self._virtual_joining = object()
        profile = getattr(self, "_profile_gen", 0)
        play = getattr(self, "_diag_gen", 0)

        def done(channels):
            if self._virtual_joining is not ticket:
                return
            self._virtual_joining = None
            if profile != getattr(self, "_profile_gen", 0):
                return
            if previous is not None and (self._last_playback is not previous
                                         or self._playing_key != previous["key"]):
                return
            if play != getattr(self, "_diag_gen", 0):
                # A provider lookup can invalidate jobs without replacing
                # this playback. Its programme timer is still ours.
                timer = getattr(self, "_virtual_timer", None)
                if previous is not None and timer is not None:
                    timer.start(1000)
                return
            channel = next((c for c in channels if c.uid == uid), None)
            now = time.time()
            guide = channel.guide(now) if channel else []
            # A stale answer may repeatedly put the same broadcast a
            # millisecond before its end. Never re-arm that expired slot.
            if (previous is not None and guide and previous["item"]["_until"] <= now
                    and previous["item"]["_slot"] == guide[0].ident):
                guide = []
            if paired != self._virtual_paired() or not guide or self.player is None:
                if previous is not None and self.player is not None:
                    self.player.stop_btn.click()
                self._virtual_say(tr("virtual_server_error"))
                return
            slot = guide[0]
            try:
                relay = self._hs_relay_for(paired)
                url = relay.virtual_url(slot.ident, slot.fmt)
            except (OSError, ValueError):
                if previous is not None:
                    self.player.stop_btn.click()
                self._virtual_say(tr("virtual_failed"))
                return
            item = {"_virtual_id": uid, "_from": slot.start, "_until": slot.end,
                    "_profile": profile, "_play": play, "_slot": slot.ident, "_fmt": slot.fmt,
                    "_pair": self._virtual_server_gen}
            self._start_playback(url, f"{channel.name} · {slot.title}", None,
                                 "virtual:" + uid, "virtual", record=False, item=item,
                                 start_at=now - slot.start, to_cast=False, own_buffer=False)
            if (getattr(self, "_last_playback", None) or {}).get("item") is item:
                self._hs_hold_relay()
            elif previous is not None and self._last_playback is previous:
                self.player.stop_btn.click()

        run_async(self.pool, lambda: sl.virtual_channels(paired), done, lambda _e: done([]))

    def _virtual_server_position_allowed(self, item: dict) -> bool:
        paired = self._virtual_paired()
        relay = getattr(self, "_hs_relay", None)
        return (paired is not None and relay is not None and relay.running and paired == relay.paired
                and item["_pair"] == self._virtual_server_gen
                and item["_virtual_id"].startswith(f"server:{paired.sid}:"))

    def _virtual_server_position(self, url: str, item: dict) -> float | None:
        now = time.time()
        if (not self._virtual_server_position_allowed(item)
                or not item["_from"] <= now < item["_until"]
                or url != self._hs_relay.virtual_url(item["_slot"], item["_fmt"])):
            return None
        return now - item["_from"]
