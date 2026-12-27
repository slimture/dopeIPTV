"""The app is not slowed down behind other windows on a Mac."""
from __future__ import annotations

from dopeiptv.core import platform_macos as mac


def test_the_system_is_told_once_and_the_computer_may_still_sleep(monkeypatch):
    monkeypatch.setattr(mac, "_awake", None)
    asked = []

    class Info:
        def beginActivityWithOptions_reason_(self, options, reason):
            asked.append(options)
            return object()

    assert mac.no_nap(Info()) and mac.no_nap(Info())
    assert len(asked) == 1 and not asked[0] & (1 << 20)     # NSActivityIdleSystemSleepDisabled


def test_a_system_that_refuses_is_no_crash(monkeypatch):
    monkeypatch.setattr(mac, "_awake", None)
    assert mac.no_nap(object()) is False
