"""Switching source and changing one's mind: only the newest switch lands,
whichever source answers first."""
from __future__ import annotations

from unittest import mock

import pytest

pytest.importorskip("PyQt6")

from dopeiptv.ui import main_window as mw  # noqa: E402
from dopeiptv.ui.main_window import MainWindow  # noqa: E402


@pytest.fixture
def host():
    w = mock.MagicMock()
    w._offline.return_value = False
    w.playlist_store.get.side_effect = lambda pid: {"id": pid, "name": pid.upper()}
    w.used = []
    w._use_source = lambda pid, client, auth, then: w.used.append(pid)
    pending = []
    with mock.patch.object(mw, "make_client", lambda pl: mock.Mock(spec=["authenticate"])), \
            mock.patch.object(mw, "run_async",
                              lambda _p, fn, done, fail: pending.append((done, fail))), \
            mock.patch.object(mw, "message_box") as box:
        w.pending, w.box = pending, box
        yield w


def test_an_abandoned_switch_never_takes_over(host):
    MainWindow.switch_playlist(host, "a")
    MainWindow.switch_playlist(host, "b")
    (a_done, _), (b_done, _) = host.pending
    b_done({})
    host._hide_busy.reset_mock()
    a_done({})                                  # the slow one, at last
    assert host.used == ["b"]
    host._hide_busy.assert_not_called()


def test_an_abandoned_switch_that_answers_first_does_not_flash_by(host):
    MainWindow.switch_playlist(host, "a")
    MainWindow.switch_playlist(host, "b")
    (a_done, _), (b_done, _) = host.pending
    a_done({})
    assert host.used == [] and not host._hide_busy.called
    b_done({})
    assert host.used == ["b"]


def test_an_abandoned_switch_s_error_is_not_shown(host):
    MainWindow.switch_playlist(host, "a")
    MainWindow.switch_playlist(host, "b")
    host.pending[0][1]("timed out")
    host.box.warning.assert_not_called()
    host._source_not_reached.assert_not_called()


def test_an_abandoned_tv_switch_lets_tv_mode_switch_again(host):
    host._profile_locked.return_value = False
    host._tv_switching = ""
    MainWindow.switch_playlist(host, "a", from_tv=True)
    assert host._tv_switching == "A"
    MainWindow.switch_playlist(host, "b")
    host.pending[0][0]({})
    assert host._tv_switching == "" and host.used == []
