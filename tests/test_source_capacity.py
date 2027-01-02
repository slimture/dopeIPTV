"""Automatic live switches wait for an empty account and displace nothing."""
from __future__ import annotations

import time
from types import SimpleNamespace as NS

import pytest

from dopeiptv.core import rec_claims
from dopeiptv.ui.mw_connections import _ConnectionsMixin
from dopeiptv.ui.mw_downloads import _DownloadsMixin
from dopeiptv.ui.source_capacity import available


class Window(_ConnectionsMixin, _DownloadsMixin):
    def __init__(self):
        self.playlist_store = NS(active_id="alias", playlists=lambda: [
            {"id": "alias", "kind": "m3u", "server": "https://tv.test/get.php?username=one"},
            {"id": "target", "kind": "xtream", "server": "https://TV.test:443", "username": "one"},
            {"id": "other", "kind": "xtream", "server": "https://tv.test", "username": "two"},
        ])
        self.client = NS(max_connections=None)
        self.player = NS(current_url=None, _dvr=None, _dvr_pool=None)
        self.rec = NS(jobs=[])
        self.cast = NS(active=None)


@pytest.mark.parametrize("limit", [None, 1, 4])
@pytest.mark.parametrize("source", ["target", "alias", "", "removed", "other"])
def test_automatic_switch_only_takes_a_first_connection(limit, source):
    w = Window()
    w.client.max_connections = limit
    assert available(w, "target") and available(w, "alias")
    assert not available(w, "") and not available(w, "removed")
    w._multiview_win = NS(cells=[NS(url="https://tv.test/live", source_id=source)])
    assert available(w, "target") == (source == "other")
    w._multiview_win = None
    w.player.current_url = "https://tv.test/live"
    assert not available(w, "target")


@pytest.mark.parametrize("source", ["target", "alias", "", "other"])
def test_shared_dvr_and_server_only_buffers(source):
    w = Window()
    session = NS(streaming=True, source=source, held_only_by=lambda who: who == "server")
    w.player._dvr_pool = NS(sessions=[session])
    assert not w._conn_uses()  # ordinary playback can free a server-only buffer
    assert available(w, "target") == (source == "other")
    session.streaming = False
    assert available(w, "target")


@pytest.mark.parametrize("state", ["waiting", "running", "paused", "failed"])
@pytest.mark.parametrize("ahead", [True, False])
def test_downloads_that_can_start_or_continue_on_their_own(state, ahead):
    w = Window()
    job = NS(source="alias", state=state, go_ahead=ahead)
    w.downloads = NS(current=lambda: job if state == "running" else None, jobs=lambda: [job])
    assert available(w, "target") == (state in ("paused", "failed"))
    assert available(w, "other")
    assert job.state == state


@pytest.mark.parametrize("extra", [
    {"_asking": 0.0}, {"_opening": True}, {"_held": True}, {"_win_asking": True},
    {"start": 0}, {"status": "recording", "inplayer": True},
    {"status": "recording", "_elsewhere": {"own": False}},
])
def test_recording_reservations_including_jobs_without_a_url(extra):
    w = Window()
    job = {"source": "alias", "status": "scheduled", "start": time.time() + 3600}
    w.rec.jobs = [job]
    assert available(w, "target")
    job.update(extra)
    assert not available(w, "target")
    assert available(w, "other")
    job["status"] = "done"
    assert available(w, "target")


def test_cast_opening_and_cast_in_progress():
    w = Window()
    w._cast_ctx = {"source_id": "alias", "row_url": "https://tv.test/live"}
    w._cast_zap_busy = True
    assert not available(w, "target")
    w._cast_zap_busy = False
    assert available(w, "target")
    w.cast.active = "TV"
    assert not available(w, "target")
    assert available(w, "other")


def test_server_reservations_and_shared_accounts():
    w = Window()
    w._home = NS(served=lambda: [{"id": "alias"}], restream=NS(in_use=lambda pid, wait=True: 0))
    assert not available(w, "target")
    assert available(w, "other")
    w._home.served = lambda: []
    w._home.restream.in_use = lambda pid, wait=True: int(pid == "alias")
    assert not available(w, "target")
    w._home = None
    w._home_stopping = NS(is_alive=lambda: True)
    assert not available(w, "target")
    w._home_stopping = None
    w.rec.claims = NS(present=lambda who: who == rec_claims.SERVER)
    assert not available(w, "target")


@pytest.mark.parametrize("field", ["_hsw_direct", "_hsw_asking", "_hsw_ext_wait", "_hsw_inflight"])
def test_an_outstanding_server_request_never_starts_an_automatic_switch(field):
    w = Window()
    setattr(w, field, object())
    assert not available(w, "target")


def test_no_settling_server_holds_or_guessing_on_accounting_errors():
    w = Window()
    w._hsw_home_uses = lambda **kwargs: pytest.fail("tried to settle a paired server hold")
    w._hsw_ext = NS(sid="pending")
    assert not available(w, "target")
    w._hsw_ext = None
    w._hsw_home_uses = None
    w._conn_uses = lambda: 1 / 0
    assert not available(w, "target")
