"""Profile-local linear video. The guide, rejoin and timer use one clock."""
from __future__ import annotations

import json
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

from dopeiptv.core import backup, profiles, virtual_channels as vc


class Settings(dict):
    value = dict.get
    setValue = dict.__setitem__


def _video(folder, name, duration):
    path = folder / (name + ".mp4")
    path.write_bytes(b"\x00\x00\x00\x18ftypisom")
    stamp = vc.fingerprint(str(path), [str(folder)], set())
    assert stamp
    return vc.Video(str(path), name, duration, *stamp)


@pytest.fixture
def channel(tmp_path):
    return vc.create("Sunday", [_video(tmp_path, "A", 1800), _video(tmp_path, "B", 2700)], now=72000)


def test_current_guide_and_rejoin_after_a_restart(channel):
    a, b = channel.videos
    settings = Settings()
    assert vc.save(settings, [channel])
    saved, = vc.load(settings)
    assert saved == channel
    now = channel.start + 42 * 60
    slot = vc.at(saved, now)
    assert slot.video == b and now - slot.start == 720
    assert vc.at(saved, channel.start).video == a
    assert vc.at(saved, channel.start + 1800).video == b
    assert vc.at(saved, channel.start + 4500).video == a
    assert vc.at(saved, channel.start - 1).video == b
    guide = vc.guide(saved, now, 3)
    assert guide[0] == slot and [s.video for s in guide] == [b, a, b]
    assert all(vc.at(saved, s.start) == s for s in guide)
    assert guide[0].end == guide[1].start == 76500


def test_shuffle_persists_and_boundaries_do_not_drift(channel, monkeypatch):
    monkeypatch.setattr(vc.random.SystemRandom, "shuffle", lambda _, values: values.reverse())
    videos = [replace(v, duration=1.23) for v in channel.videos]
    ch = vc.create("Mix", videos, True, now=1700000000.1)
    settings = Settings()
    assert vc.save(settings, [ch])
    restored, = vc.load(settings)
    assert restored.shuffled and restored.videos == tuple(reversed(videos))
    slots = vc.guide(restored, ch.start + 123000.0, 100000)
    assert len(slots) == vc.MAX_FILES and slots[0].video == videos[1]
    for i, slot in enumerate(slots):
        assert vc.at(restored, slot.start) == slot
        assert vc.at(restored, slot.end - 0.001) == slot
        assert slot.video == videos[1 - i % 2]


def test_profile_ownership_and_no_backup():
    from dopeiptv.core import sync
    assert profiles.is_own(vc.KEY)
    assert not sync.syncable(vc.KEY)
    assert not sync.syncable(profiles.stored_key(vc.KEY, "viewer"))
    assert not backup.covered("main", vc.KEY)
    assert not backup.covered("main", profiles.stored_key(vc.KEY, "viewer"))
    assert profiles.stored_key(vc.KEY, "one") != profiles.stored_key(vc.KEY, "two")


@pytest.mark.parametrize("change", [
    {"duration": 0}, {"duration": float("nan")}, {"duration": None}, {"size": True},
    {"duration": -300}, {"duration": 7 * 86400 + 1}, {"path": "https://example.org/a.mp4"},
    {"path": "//server/movie.mp4"}, {"path": "file:///tmp/x.mp4"}, {"path": "/tmp/x.m3u8"}])
def test_bad_files_never_create_a_schedule(channel, change):
    bad = replace(channel.videos[0], **change)
    with pytest.raises(ValueError):
        vc.create("TV", [bad])
    settings = Settings()
    assert vc.save(settings, [channel])
    obj = json.loads(settings[vc.KEY])
    obj["channels"][0]["videos"][0].update(change)
    settings[vc.KEY] = json.dumps(obj)
    assert not vc.load(settings)


def test_bad_data_and_duplicate_names(channel):
    s = Settings()
    assert not vc.save(s, [channel, vc.create("sunday", channel.videos)])
    assert not vc.save(s, [channel, replace(channel, name="two")])
    for raw in ("oops", '{"version": 2}', '{"version": 1, "channels": [{}]}',
                '{"version": 1, "channels": [{"videos": [null]}]}'):
        s[vc.KEY] = raw
        assert not vc.load(s)


def test_removed_root_link_in_progress_and_replacement_are_rejected(channel, tmp_path):
    v = channel.videos[0]
    roots = [str(tmp_path)]
    assert vc.available(v, roots, set())
    assert not vc.available(v, [], set())
    assert not vc.available(v, [str(tmp_path)[:-1]], set())
    assert not vc.available(v, roots, {v.path})
    part = tmp_path / "A.mp4.dl.json"
    part.touch()
    assert not vc.available(v, roots, set())
    part.unlink()
    path = tmp_path / "A.mp4"
    path.write_bytes(b"different")
    assert not vc.available(v, roots, set())
    path.unlink()
    assert not vc.available(v, roots, set())
    try:
        path.symlink_to(channel.videos[1].path)
    except OSError:
        return
    assert vc.fingerprint(str(path), roots, set()) is None


def test_probe_only_files_inside_a_current_root(channel, tmp_path, monkeypatch):
    from dopeiptv.core.recording import RecordingManager
    from dopeiptv.services import server_transcode as probe
    calls = []
    v = channel.videos[0]
    roots = [str(tmp_path)]
    monkeypatch.setattr(RecordingManager, "ffmpeg", lambda: "ffmpeg")
    info = ("Input #0, mov,mp4, from 'file:x':\n"
            "  Duration: 00:30:00.00, start: 0.00\n"
            "  Stream #0:0: Video: h264, yuv420p, 720x480\n")
    monkeypatch.setattr(probe, "_probe_run", lambda _, path: calls.append(path) or info)
    for path in ("http://example.org/watch.mp4", v.path + ".m3u8", "/dev/null", os.devnull):
        assert not vc.inspect(path, "A", False, roots, set(), probe.local_video_duration)
    assert not vc.inspect(v.path, "A", False, roots, {v.path}, probe.local_video_duration)
    assert not calls
    assert vc.inspect(v.path, "A", False, roots, set(), probe.local_video_duration) == v
    assert calls == [v.path]
    for bad in (info.replace("Video:", "Audio:"), info.replace("mov,mp4", "hls"),
                info.replace("00:30:00.00", "N/A"), ""):
        monkeypatch.setattr(probe, "_probe_run", lambda *_, bad=bad: bad)
        assert not vc.inspect(v.path, "A", False, roots, set(), probe.local_video_duration)


@pytest.fixture
def window(channel, tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import mw_virtual_channels as ui

    class Window(ui._VirtualChannelsMixin):
        _profile_gen = 1
        _diag_gen = 0
        _locked = _kids = False
        _last_playback = _playing_group = _playing_key = None
        settings = Settings()
        parental = SimpleNamespace(has_pin=lambda: False, session_unlocked=False)
        rec = SimpleNamespace(directory=lambda: str(tmp_path), jobs=[], _remuxing=set())
        player = SimpleNamespace()
        plays = []
        notices = []
        clock = channel.start + 60

        def _profile_locked(self):
            return self._locked

        def _profile_kids(self):
            return self._kids

        def _local_dirs(self):
            return [str(tmp_path)]

        def _show_toast(self, words, _duration):
            self.notices.append(words)

        def _start_playback(self, url, title, icon, key, kind, **kw):
            self.plays.append((url, kw))
            self._last_playback = dict(url=url, title=title, key=key, kind=kind, **kw)
            self._playing_group, self._playing_key = kind, key

        def stop(self):
            self._playing_group = self._playing_key = None
            self._diag_gen += 1

    w = Window()
    w.player.stop_btn = SimpleNamespace(click=w.stop)
    assert vc.save(w.settings, [channel])
    monkeypatch.setattr(ui, "time", SimpleNamespace(time=lambda: w.clock,
                                                   localtime=ui.time.localtime, strftime=ui.time.strftime))
    return w


def test_autoplay_recomputes_clock_and_late_callbacks_cannot_restart(window, channel):
    w = window
    w._virtual_tune(channel.uid)
    first = w._last_playback
    path, info = w.plays[0]
    assert info["start_at"] == 60 and path == channel.videos[0].path
    assert not info["record"] and not info["to_cast"] and not info["own_buffer"]
    assert w._virtual_position(path, info["item"]) == 60
    w.clock += 1800
    assert w._virtual_position(path, info["item"]) is None
    w._virtual_tick(first)
    assert len(w.plays) == 2 and w.plays[-1][0] == channel.videos[1].path
    assert w.plays[-1][1]["start_at"] == 60
    w._virtual_tick(first)
    second = w._last_playback
    w.stop()
    assert w._virtual_position(second["url"], second["item"]) is None
    w.clock += 3500
    w._virtual_tick(second)
    assert len(w.plays) == 2


def test_join_in_first_second_is_a_clock_position_not_a_resume(window, channel, monkeypatch):
    from dopeiptv.media import embedded

    window.clock = channel.start + 0.82
    window._virtual_tune(channel.uid)
    path, info = window.plays[0]
    offset = window._virtual_position(path, info["item"])
    assert offset == pytest.approx(0.82)

    # Inspect the option at the point the player passes on the address,
    # without actually opening a file or starting a decoder.
    class BeforeLoad(Exception):
        pass

    def before_load(_mpv, _path):
        raise BeforeLoad

    monkeypatch.setattr(embedded, "_opened_for", before_load)
    player, core = SimpleNamespace(), {}
    for clock, start, expected in ((True, offset, "0.82"), (False, offset, "none"),
                                   (True, 1, "1.0"), (False, 1, "none"),
                                   (False, 42, "42.0"), (True, 0, "none")):
        with pytest.raises(BeforeLoad):
            embedded.EmbeddedPlayer._play_load(player, core, path, "A", start, None,
                                               False, None, clock_start=clock)
        assert core["start"] == expected


def test_missing_next_video_stops_without_a_retry(window, channel):
    w = window
    w._virtual_tune(channel.uid)
    old = w._last_playback
    os.unlink(channel.videos[1].path)
    w.clock += 1800
    w._virtual_tick(old)
    assert w.notices and w._playing_key is None
    w._virtual_tick(old)
    assert len(w.plays) == len(w.notices) == 1


def test_profile_demo_parental_and_busy_checks_at_open(window, channel):
    w = window
    w._virtual_tune(channel.uid)
    path, info = w.plays[0]
    for key in ("_locked", "_kids", "_demo_kept"):
        setattr(w, key, True)
        assert not w._virtual_rows()
        w._virtual_tune(channel.uid)
        setattr(w, key, None)
    w.parental.has_pin = lambda: True
    assert not w._virtual_rows()
    w.parental.session_unlocked = True
    assert w._virtual_rows()
    w.rec.jobs = [{"status": "recording", "path": path}]
    assert w._virtual_position(path, info["item"]) is None
    w.rec.jobs = []
    w._profile_gen += 1
    assert w._virtual_position(path, info["item"]) is None
    w._virtual_tick(w._last_playback)
    assert len(w.plays) == 1 and w._playing_group is None


def test_provider_lookup_does_not_cancel_active_programme(window, channel):
    from dopeiptv.ui.main_window import MainWindow
    w = window
    w._virtual_tune(channel.uid)
    events = []
    w._virtual_timer = SimpleNamespace(stop=lambda: events.append("stop"),
                                       deleteLater=lambda: events.append("delete"))
    MainWindow._invalidate_play_jobs(w)
    assert w._virtual_timer and not events
    w.clock += 1800
    w._virtual_tick(w._last_playback)
    assert len(w.plays) == 2
    MainWindow._invalidate_play_jobs(w, replacing=True)
    assert events == ["stop", "delete"] and w._virtual_timer is None


def test_a_cell_and_a_cast_cannot_take_a_channel_as_an_ordinary_file(window, channel):
    from dopeiptv.ui.mw_cast import _CastMixin
    from dopeiptv.ui.mw_multiview import _MultiviewMixin
    w = window
    w._virtual_tune(channel.uid)
    w.player.current_url = w._last_playback["url"]
    assert not _CastMixin.can_cast_playing(w)
    _CastMixin.cast_playing(w)
    _MultiviewMixin._send_docked_to_multiview(w)
    assert not getattr(w, "_mv_docked", None)
    assert len(w.plays) == 1


def test_pause_holds_an_ended_slot_until_resume_and_natural_eof_moves_on(window, channel):
    w = window
    w._virtual_tune(channel.uid)
    old = w._last_playback
    waits = []
    w._virtual_timer = SimpleNamespace(start=waits.append)
    w.clock += 1800
    w.player._paused = True
    w._virtual_tick(old)
    assert waits and len(w.plays) == 1
    w.player._eof_seen = True
    w._virtual_tick(old)
    assert len(w.plays) == 2 and w.plays[-1][0] == channel.videos[1].path
    w.player._paused = w.player._eof_seen = False
    w.clock += 6
    w._virtual_rejoin()
    assert len(w.plays) == 3 and w.plays[-1][1]["start_at"] == 66


@pytest.mark.parametrize("step, plays", [(1, 1), (60, 2)])
def test_a_long_pause_goes_on_where_it_stood_and_a_suspend_rejoins(window, channel, step, plays):
    """The clock was not looked at while paused, so 10 s of pause was taken
    for a suspend and the picture jumped ahead as it went on."""
    w = window
    w._virtual_tune(channel.uid)
    last = w._last_playback
    w._virtual_timer = SimpleNamespace(start=lambda _ms: None)
    last["item"]["_checked"] = w.clock
    w.player._paused = True
    for _ in range(30):
        w.clock += 1
        w._virtual_tick(last)
    w.clock += step         # 60: the computer slept while it was paused
    w._virtual_tick(last)
    w.player._paused = False
    w.clock += 1
    w._virtual_tick(last)
    assert len(w.plays) == plays


def test_disabled_hides_commands_and_tv_shelf_but_keeps_saved_channels(window, channel):
    from dopeiptv.core import optional_tools
    w = window
    visible, shelf = [], []
    w._menu_actions = {"virtual_channels": SimpleNamespace(setVisible=visible.append)}
    w._tv_page = SimpleNamespace(screens={"home": SimpleNamespace(_virtual_refresh=shelf.append)})
    w._virtual_tune(channel.uid)
    old = w._last_playback
    optional_tools.set_enabled(w.settings, "virtual", False)
    w._virtual_tools_changed()
    assert visible == [False] and shelf == [[]] and w._virtual_rows() == []
    w._virtual_menu(None, {})
    w._virtual_tune(channel.uid)
    assert len(w.plays) == 1
    waits = []
    w._virtual_timer = SimpleNamespace(start=waits.append)
    w._virtual_tick(old)
    assert waits and w._playing_group == "virtual"
    w.clock += 1800
    w._virtual_tick(old)
    assert len(w.plays) == 1 and w._playing_group is None
    optional_tools.set_enabled(w.settings, "virtual", True)
    w._virtual_tools_changed()
    assert visible[-1] and shelf[-1] == [channel]


def test_tv_shelf_ok_guide_and_hiding_recheck_the_profile(window, channel, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from dopeiptv.ui import tv_mode
    from dopeiptv.ui.tv_widgets import TvShelf

    app = QApplication.instance() or QApplication([])
    w = window
    page = SimpleNamespace(window=w, current="home", focus_into=lambda: None)
    screen = tv_mode.HomeScreen(page)
    page.screens = {"home": screen}
    page.run = lambda payload: tv_mode.TvPage.run(page, payload)
    screen._virtual = TvShelf("TV", screen)
    monkeypatch.setattr(tv_mode, "time", SimpleNamespace(time=lambda: w.clock))
    screen._virtual_refresh([channel])
    tile, = screen._virtual.tiles()
    page.focus_widget = lambda: tile
    assert tile.sub == tile.accessibleDescription() == "A"
    assert not screen.focused_item(tile)
    assert tv_mode.TvPage.handle(page, "ok") and len(w.plays) == 1
    questions = []
    w._tv_ask = lambda title, text, *a, **k: questions.append((title, text))
    assert tv_mode.TvPage.handle(page, "guide")
    assert questions[0][0] == channel.name and "B" in questions[0][1]
    w.clock += 1800
    screen._virtual_refresh()
    assert tile.sub == "B"
    w._kids = True
    screen._virtual_refresh()
    assert screen._virtual.isHidden() and not screen._virtual.tiles()
    page.run(tile.payload)
    assert len(w.plays) == 1
    screen.deleteLater()
    app.processEvents()


def test_disguised_playlist_never_reaches_probe_or_player(tmp_path, monkeypatch):
    from dopeiptv.services import server_transcode as probe
    path = tmp_path / "playlist.mp4"
    roots = [str(tmp_path)]
    path.write_text("ffconcat version 1.0\nfile '/tmp/other.mp4'\n", encoding="utf-8")
    stamp = vc.fingerprint(str(path), roots, set())
    assert stamp
    video = vc.Video(str(path), "Not a video", 40, *stamp)
    monkeypatch.setattr(probe, "_probe_run", lambda *_: pytest.fail("untrusted playlist"))
    assert not vc.inspect(video.path, video.title, False, roots, set(), probe.local_video_duration)
    assert not vc.available(video, roots, set())


def test_tv_refresh_reuses_only_an_unchanged_channel_list_in_the_same_profile(window, channel):
    w = window
    first, = w._virtual_rows()
    assert w._virtual_rows()[0] is first
    assert vc.save(w.settings, [replace(channel, name="Saturday")])
    second, = w._virtual_rows()
    assert second.name == "Saturday"
    w._profile_gen += 1
    assert w._virtual_rows()[0] is not second
    w._locked = True
    assert not w._virtual_rows() and not w._virtual_cache


def test_private_playback_adds_no_channel_or_history(window, channel, monkeypatch):
    from dopeiptv.core import privacy
    w = window
    monkeypatch.setattr(privacy, "private", lambda: True)
    w._virtual_menu(None, {})
    w._virtual_tune(channel.uid)
    path, info = w.plays[0]
    assert not info["record"] and path == channel.videos[0].path
    assert vc.load(w.settings) == [channel]


@pytest.mark.parametrize("failed", [False, True])
def test_open_editor_or_unreadable_file_list_closes_on_profile_switch(window, channel, monkeypatch, failed):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QListWidget, QWidget
    from dopeiptv.ui import mw_virtual_channels as ui

    app = QApplication.instance() or QApplication([])

    class Host(QWidget, type(window)):
        pool = None

    w = Host()
    monkeypatch.setattr(ui, "run_async", lambda _pool, work, done, _fail: done(work()))
    monkeypatch.setattr(vc, "inspect", lambda *_: None if failed else channel.videos[0])
    seen = []

    def switch():
        dialog = app.activeModalWidget()
        if dialog is not None:
            listing = dialog.findChild(QListWidget)
            seen.append(listing.item(0).text() if listing else getattr(dialog, "_text", ""))
        w._profile_gen += 1

    def abort():
        seen.append("timeout")
        dialog = app.activeModalWidget()
        if dialog is not None:
            dialog.reject()

    deadline = QTimer(w)
    deadline.setSingleShot(True)
    deadline.timeout.connect(abort)
    deadline.start(2000)
    QTimer.singleShot(0, switch)
    video = channel.videos[0]
    w._virtual_read([{"_kind": "local", "_path": video.path, "name": video.title}],
                    False, w._profile_gen)
    deadline.stop()
    assert len(seen) == 1 and seen[0].endswith(video.title)
    assert app.activeModalWidget() is None
    assert w._virtual_allowed() and not w.plays and vc.load(w.settings) == [channel]
    w.deleteLater()


def test_tv_guide_closes_and_ignores_late_ok_after_switch_to_another_adult(window, channel):
    w = window

    def ask(_title, _text, _options, *, stay):
        assert stay()
        w._profile_gen += 1
        assert w._virtual_allowed()
        assert not stay()
        return 0

    w._tv_ask = ask
    w._virtual_tv_guide(channel.uid)
    assert not w.plays
