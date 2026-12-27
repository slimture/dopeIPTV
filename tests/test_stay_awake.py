"""The computer stays awake while others use it (core/stay_awake.py)."""
from __future__ import annotations

from dopeiptv.core import platform_macos, platform_windows, stay_awake
from dopeiptv.core.stay_awake import GRACE_S, StayAwake, records


class Lock:
    held = False
    times = 0

    def acquire(self, reason):
        self.held, self.times = True, self.times + 1

    def release(self):
        self.held = False


def test_awake_while_media_is_sent_and_for_a_moment_after():
    a = StayAwake(Lock())
    assert not a.look(0, False, 0.0)
    assert a.look(1000, False, 30.0) and a.look(2000, False, 60.0)
    assert a.look(2000, False, 60.0 + GRACE_S - 1)      # paused
    assert not a.look(2000, False, 60.0 + GRACE_S)
    assert a.look(2001, False, 1000.0) and a._lock.times == 2


def test_a_server_started_anew_counts_from_nothing():
    a = StayAwake(Lock())
    a.look(5000, False, 0.0)
    assert not a.look(0, False, GRACE_S + 1)
    assert a.look(10, False, GRACE_S + 31)


def test_awake_as_long_as_something_is_recorded():
    a = StayAwake(Lock())
    assert a.look(0, True, 0.0) and a.look(0, True, 9999.0)
    assert not a.look(0, False, 10029.0)
    a.look(0, True, 10059.0)
    a.close()
    assert not a.held


def test_what_the_other_recorder_records_is_its_own_to_keep_awake():
    assert not records([{"status": "scheduled"}, {"status": "recording", "_elsewhere": {"who": "x"}}])
    assert records([{"status": "recording"}]) and not records(None)


def test_nothing_is_asked_of_the_system_before_it_is_needed(monkeypatch):
    monkeypatch.setattr(stay_awake, "_system_lock", lambda: 1 / 0)
    assert not StayAwake().look(0, False)


def test_the_screen_may_go_dark_on_a_mac(monkeypatch):
    started = []
    monkeypatch.setattr(platform_macos.subprocess, "Popen", lambda argv, **_k: started.append(argv))
    platform_macos.WakeLockMacOS(screen=False).acquire()
    platform_macos.WakeLockMacOS().acquire()
    assert "-d" not in started[0] and "-i" in started[0] and "-d" in started[1]


def test_two_locks_on_windows_do_not_undo_each_other(monkeypatch):
    W, told = platform_windows.WakeLockWindows, []
    monkeypatch.setattr(W, "_wants", {})

    def tell(self):
        flags = 0
        for each in self._wants.values():
            flags |= each
        told.append(flags)
    monkeypatch.setattr(W, "_tell", tell)
    video, server = W(), W(screen=False)
    both = W.ES_SYSTEM_REQUIRED | W.ES_DISPLAY_REQUIRED
    server.acquire("")
    video.acquire("")
    video.release()
    server.release()
    assert told == [W.ES_SYSTEM_REQUIRED, both, W.ES_SYSTEM_REQUIRED, 0]


def test_the_window_asks_with_what_its_server_sent_and_lets_go_as_it_closes():
    from types import SimpleNamespace as NS

    from dopeiptv.ui.mw_server import _ServerMixin as ServerMixin
    w = NS(_home=NS(media_traffic=NS(sent=lambda: 500)), rec=NS(jobs=[]), _awake=StayAwake(Lock()),
           _awake_timer=NS(stop=lambda: None))
    ServerMixin._stay_awake_look(w)
    assert w._awake.held
    ServerMixin._stay_awake_close(w)
    assert not w._awake.held
    w._home, w._awake = None, StayAwake(Lock())
    w.rec.jobs = [{"status": "recording"}]
    ServerMixin._stay_awake_look(w)
    assert w._awake.held
