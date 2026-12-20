"""Local account check before and after releasing the live player.

An automatic switch may use the first connection only, even when the
account allows more. It never asks, stops a download or evicts a viewer.
"""
from __future__ import annotations

import time
from typing import Any

from ..core import connections, rec_claims


def available(win: Any, target_id: str, *, preflight: bool = False, booking: dict | None = None) -> bool:
    """Only the initial check may discount the outgoing player."""
    try:
        if booking is not None:
            from ..core import rec_target
            accounts = rec_target.accounts(win.playlist_store.playlists())
            if (getattr(win, "_hs_paired", lambda: None)()
                    or not rec_target.matches(booking, win.playlist_store.get(target_id))):
                return False
        else:
            accounts = win._conn_accounts()
        if not target_id or not accounts.get(target_id):
            return False
        account = accounts[target_id]

        def same(source: object) -> bool:
            # A job or a buffer without a known source counts on every account.
            return accounts.get(str(source or ""), account) == account

        # A local server can admit a viewer between counting and starting.
        # An independent recorder's server has no live count here.
        home = getattr(win, "_home", None)
        stopping = getattr(win, "_home_stopping", None)
        rec = getattr(win, "rec", None)
        claims = getattr(rec, "claims", None)
        if ((booking is None and home is not None and any(same(p.get("id")) for p in home.served()))
                or (stopping is not None and stopping.is_alive())
                or (claims is not None and claims.present(rec_claims.SERVER))
                or win._conn_served(target_id)):
            return False

        # The caller excludes paired clients. Do not let _conn_uses settle a
        # lingering external player's server hold (which could send a request).
        external = [getattr(win, "_hsw_ext", None), *(getattr(win, "_hsw_ext_others", None) or ())]
        if (any(getattr(x, "sid", None) for x in external)
                or any(getattr(win, name, None) for name in (
                    "_hsw_asking", "_hsw_direct", "_hsw_ext_wait", "_hsw_pending", "_hsw_inflight"))):
            return False

        pending = getattr(win, "_external_source_wait", None)
        if pending is not None and same(pending):
            return False
        if any(same(pid) and proc.poll() is None for pid, proc in getattr(win, "_external_streams", ())):
            return False

        # Normal accounting includes the player, multiview, casts and server
        # counts. The final checks always require the actual release.
        uses = connections.on_accounts(win._conn_uses(free_player=preflight), accounts)
        if connections.own_count(uses, account) or any(u.source not in accounts for u in uses):
            return False

        # A shared DVR still reads its source, even if a device alone keeps
        # it alive. A frozen session retaining only old segments is free.
        player = win.player
        pool = getattr(player, "_dvr_pool", None)
        sessions = (getattr(player, "_dvr", None), *(pool.sessions if pool is not None else ()))
        if booking is not None and not rec_target.idle(booking, accounts, rec.jobs, sessions):
            return False
        for session in sessions:
            if (session is not None and session.streaming
                    and getattr(session, "state", "") not in ("failed", "stopped")
                    and same(getattr(session, "source", ""))):
                return False

        # The normal count omits downloads that yield and jobs awaiting an
        # address. The download thread may already have permission to start.
        downloads = getattr(win, "downloads", None)
        if downloads is not None:
            current = downloads.current()
            if current is not None and same(current.source):
                return False
            if any(j.state in ("running", "waiting") and same(j.source) for j in downloads.jobs()):
                return False
        # For a booking the recorder admits its own queue in priority order.
        # rec_target.idle already checked active and opening jobs.
        now = time.time()
        due = rec.jobs if booking is None and rec is not None else ()
        for job in due:
            if not same(job.get("source")):
                continue
            if job.get("status") == "recording":
                return False
            if job.get("status") == "scheduled" and (
                    job.get("_asking") is not None or job.get("_opening")
                    or job.get("_win_asking") or job.get("_held") or job["start"] <= now):
                return False

        # A cast can be opening before the receiver reports it as active.
        cast = getattr(win, "cast", None)
        ctx = getattr(win, "_cast_ctx", None) or {}
        if same(ctx.get("source_id")) and (
                getattr(cast, "active", None) is not None or getattr(win, "_cast_device", None)
                or getattr(win, "_cast_inflight", 0) or getattr(win, "_cast_zap_busy", False)
                or ctx.get("_zap_pending") or getattr(cast, "preparing", lambda: False)()):
            return False
        if booking is not None and home is not None:
            return bool(home.restream.recording_turn({pid for pid in accounts if same(pid)}))
        return True
    except Exception:
        # A source removed or a service shutting down must not open a stream.
        return False
