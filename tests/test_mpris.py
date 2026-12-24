"""MPRIS media session: what the desktop is told and what it can do.

The D-Bus half runs against a private session bus (dbus-run-session) in a
subprocess when one can be started; the host logic is checked directly.
"""
import os
import shutil
import subprocess
import sys
import textwrap

import pytest

from dopeiptv.services import mpris

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_clean_fills_and_types_every_field():
    s = mpris._clean({"status": "Playing", "length": "12.5", "volume": 3,
                      "position": -4, "can_next": 1})
    assert s["status"] == "Playing"
    assert s["length"] == 12.5
    assert s["volume"] == 1.0          # clamped to the spec's 0-1
    assert s["position"] == 0.0
    assert s["can_next"] is True and s["can_seek"] is False
    assert mpris._clean({"status": "Buffering"})["status"] == "Stopped"


class _Host:
    def __init__(self):
        self.snap = {"status": "Stopped"}
        self.calls = []

    def mpris_snapshot(self):
        return dict(self.snap)

    def mpris_position(self):
        return self.snap.get("position", 0.0)

    def mpris_command(self, name, arg=None):
        self.calls.append((name, arg))


def test_metadata_and_track_change(qapp=None):
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    host = _Host()
    svc = mpris.MprisService(host)
    svc._bus = object()                 # pretend to be on a bus
    sent = []
    svc._send_changed = lambda changed: sent.append(changed)
    host.snap = {"status": "Playing", "track": "live:1", "title": "SVT1",
                 "artist": "Rapport", "art": "file:///tmp/x.png"}
    svc.refresh()
    assert sent and sent[-1]["PlaybackStatus"] == "Playing"
    first = svc.track_path()
    assert first.startswith("/org/dopeiptv/track/")
    meta = sent[-1]["Metadata"]
    assert meta["xesam:title"] == "SVT1"
    assert "mpris:length" not in meta  # a channel has no length
    host.snap = dict(host.snap, track="live:2", title="SVT2")
    svc.refresh()
    assert svc.track_path() != first
    host.snap = {"status": "Stopped"}
    svc.refresh()
    assert svc.track_path() == mpris.NO_TRACK


def test_a_picture_s_address_with_a_login_in_it_is_not_said_on_the_bus():
    """Every program on the session bus reads the metadata, and KDE Connect
    passes it on to a phone. A media server's pictures carry the account's
    token in their address (Plex's X-Plex-Token)."""
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    host = _Host()
    svc = mpris.MprisService(host)
    svc._bus = object()
    sent = []
    svc._send_changed = lambda changed: sent.append(changed)

    def art_of(art):
        host.snap = {"status": "Playing", "track": "vod:" + art, "title": "Film", "art": art}
        svc.refresh()
        return sent[-1]["Metadata"].get("mpris:artUrl")
    plex = ("http://192.168.1.5:32400/photo/:/transcode?width=320&height=480"
            "&url=%2Flibrary%2Fmetadata%2F1%2Fthumb&X-Plex-Token=s3cr3tT0ken")
    assert art_of(plex) is None
    assert art_of("http://anna:pw@box.lan/logo.png") is None
    assert art_of("http://iptv.example:8080/live/anna/hunter2/12.png") is None
    assert art_of("https://emby.lan/Items/7/Images/Primary?api_key=abcdef0123") is None
    # A plain logo's address is said as it always was; so is a local copy
    # where the app's own pictures are (core/picture_files.py) - never a
    # file elsewhere.
    assert art_of("https://image.tmdb.org/t/p/w500/abc.jpg") == "https://image.tmdb.org/t/p/w500/abc.jpg"
    from dopeiptv.core import picture_files
    picture_files.trust("test-mpris", ["/home/u/.cache/dopeiptv/images", "/home/u/Music"])
    try:
        assert art_of("file:///home/u/.cache/dopeiptv/images/ab12.png") == \
            "file:///home/u/.cache/dopeiptv/images/ab12.png"
        assert art_of("/home/u/Music/cover.jpg") == "file:///home/u/Music/cover.jpg"
        assert art_of("/home/u/secret/cover.jpg") is None
    finally:
        picture_files.trust("test-mpris", [])
    assert art_of("javascript:alert(1)") is None


_CHILD = textwrap.dedent(r"""
    import os, subprocess, sys
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication
    from dopeiptv.services import mpris

    app = QApplication([])
    calls = []

    class Host:
        def mpris_snapshot(self):
            return {"status": "Playing", "track": "vod:7", "title": "Big Buck",
                    "artist": "Blender", "length": 600.0, "position": 42.0,
                    "can_seek": True, "can_next": True, "volume": 0.5}
        def mpris_position(self):
            return 42.0
        def mpris_command(self, name, arg=None):
            calls.append((name, arg))

    svc = mpris.MprisService(Host())
    assert svc.start(), "could not join the session bus"
    dest = (svc.bus_name, "/org/mpris/MediaPlayer2")

    def busctl(*args):
        return subprocess.run(["busctl", "--user", *args], capture_output=True,
                              text=True, timeout=10).stdout

    import threading
    out = []

    def drive():
        # On its own thread: busctl asks THIS process, whose event loop has
        # to keep running to answer.
        meta = busctl("get-property", *dest, mpris.PLAYER_IFACE, "Metadata")
        out.append("META " + meta.strip())
        out.append("POS " + busctl("get-property", *dest, mpris.PLAYER_IFACE,
                                   "Position").strip())
        out.append("STATUS " + busctl("get-property", *dest,
                                      mpris.PLAYER_IFACE,
                                      "PlaybackStatus").strip())
        busctl("call", *dest, mpris.PLAYER_IFACE, "PlayPause")
        busctl("call", *dest, mpris.PLAYER_IFACE, "Seek", "x", "5000000")
        busctl("call", *dest, mpris.PLAYER_IFACE, "SetPosition", "ox",
               "/org/dopeiptv/track/1", "90000000")
        busctl("call", *dest, mpris.PLAYER_IFACE, "Next")
        busctl("set-property", *dest, mpris.PLAYER_IFACE, "Volume", "d",
               "0.25")
        out.append("DONE")

    worker = threading.Thread(target=drive, daemon=True)

    def check():
        worker.start()
        QTimer.singleShot(100, wait)

    def wait():
        if worker.is_alive():
            QTimer.singleShot(100, wait)
            return
        QTimer.singleShot(300, finish)

    def finish():
        for line in out:
            print(line)
        print("CALLS", calls)
        svc.stop()
        app.quit()

    QTimer.singleShot(200, check)
    app.exec()
""")


@pytest.mark.skipif(not sys.platform.startswith("linux")
                    or not shutil.which("dbus-run-session")
                    or not shutil.which("busctl"),
                    reason="needs dbus-run-session and busctl")
def test_the_desktop_sees_and_drives_the_session():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run(
        ["dbus-run-session", "--", sys.executable, "-c", _CHILD],
        capture_output=True, text=True, env=env, cwd=_REPO_ROOT, timeout=120)
    out = proc.stdout
    if "could not join the session bus" in proc.stderr:
        pytest.skip("no session bus could be started here")
    assert '"mpris:length" x 600000000' in out, out + proc.stderr
    assert '"xesam:artist" as 1 "Blender"' in out
    assert '"xesam:title" s "Big Buck"' in out
    assert "POS x 42000000" in out
    assert 'STATUS s "Playing"' in out
    assert "('playpause', None)" in out
    assert "('seek', 5.0)" in out
    assert "('set_position', 90.0)" in out
    assert "('next', None)" in out
    assert "('volume', 0.25)" in out


# -- the window's half (ui/mw_mpris.py), on a stand-in window -------------

class _Slider:
    def __init__(self, v):
        self.v = v

    def value(self):
        return self.v


class _Button:
    def __init__(self, calls):
        self.calls = calls

    def click(self):
        self.calls.append("stop button")


class _Player:
    def __init__(self, calls):
        self.calls = calls
        self.current_url = "http://x/movie/1.mkv"
        self._paused = False
        self._seek_mode = "vod"
        self.vol = _Slider(40)
        self.stop_btn = _Button(calls)

    def playback_position(self):
        return 30.0

    def playback_duration(self):
        return 5400.0

    def toggle_pause(self):
        self.calls.append("toggle")
        self._paused = not self._paused

    def _relative_seek(self, s):
        self.calls.append(("rel", s))

    def _do_seek(self, s):
        self.calls.append(("abs", s))

    def _set_volume(self, v):
        self.calls.append(("vol", v))


def _window(kind="movie"):
    from types import SimpleNamespace

    from dopeiptv.ui.mw_mpris import _MprisMixin

    calls = []

    class Win(_MprisMixin):
        def __init__(self):
            self.player = _Player(calls)
            self._playing_key = "k1"
            self._last_playback = {"kind": kind, "title": "Sintel",
                                   "icon_url": None,
                                   "item": {"stream_id": 1},
                                   "series_ctx": {"name": "Blender Shorts"}}
            self.xmltv = SimpleNamespace(
                current_programme=lambda it: {"title": "Rapport"})
            self.logos = SimpleNamespace(disk_file=lambda u: None)

        def _multiview_active(self):
            return None

        prev = False

        def _has_next_episode(self):
            return True

        def _has_previous_episode(self):
            return self.prev

        def _advance_episode(self, direction, ask=True):
            calls.append(("episode", direction))

        def _play_next_episode(self):
            calls.append("next episode")

        def _zap(self, d):
            calls.append(("zap", d))

        def _toggle_pause_shortcut(self):
            calls.append("mv pause")

    return Win(), calls


def test_window_reports_what_is_playing():
    w, _ = _window("movie")
    s = w.mpris_snapshot()
    assert s["status"] == "Playing" and s["title"] == "Sintel"
    assert s["length"] == 5400.0 and s["can_seek"]
    assert not s["can_next"] and not s["can_prev"]
    assert s["volume"] == 0.4
    live, _ = _window("live")
    live.player._seek_mode = "live"
    s = live.mpris_snapshot()
    assert s["artist"] == "Rapport"       # what the channel is showing
    assert s["length"] == 0.0 and not s["can_seek"]
    assert s["can_next"] and s["can_prev"]
    ep, _ = _window("episode")
    assert ep.mpris_snapshot()["artist"] == "Blender Shorts"
    assert ep.mpris_snapshot()["can_next"] and not ep.mpris_snapshot()["can_prev"]
    ep.prev = True                        # an episode before it in its queue
    assert ep.mpris_snapshot()["can_prev"]
    w.player.current_url = None
    assert w.mpris_snapshot()["status"] == "Stopped"


def test_the_desktop_is_told_the_playback_speed():
    # At double speed the desktop was told 1.0, and its progress bar went on
    # at normal speed until the next pause.
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    w, _ = _window("movie")
    assert w.mpris_snapshot()["rate"] == 1.0        # a player with no speeds
    w.player.speed = lambda: 2.0
    host = _Host()
    svc = mpris.MprisService(host)
    svc._bus = object()
    sent = []
    svc._send_changed = lambda changed: sent.append(changed)
    host.snap = dict(w.mpris_snapshot(), rate=1.0)
    svc.refresh()
    assert "Rate" not in sent[-1]
    host.snap = w.mpris_snapshot()
    svc.refresh()
    assert sent[-1] == {"Rate": 2.0, "MinimumRate": 1.0, "MaximumRate": 2.0}
    host.snap = dict(host.snap, rate=0.5)
    svc.refresh()
    assert sent[-1] == {"Rate": 0.5, "MinimumRate": 0.5, "MaximumRate": 1.0}
    assert mpris._clean({"rate": float("inf")})["rate"] == mpris._clean({"rate": "x"})["rate"] == 1.0


def test_double_speed_is_no_seek(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    now = [100.0]
    monkeypatch.setattr(mpris.time, "monotonic", lambda: now[0])
    svc = mpris.MprisService(_Host())
    svc._bus = object()
    svc._send_changed = lambda changed: None
    seeked = []

    class Adaptor:
        class Seeked:
            emit = staticmethod(seeked.append)
    svc.player_adaptor = Adaptor()
    base = {"status": "Playing", "track": "vod:1", "title": "T", "length": 600.0,
            "can_seek": True, "rate": 2.0}
    for at in (0.0, 5.0, 10.0):                     # a busy moment between two looks
        now[0] = 100.0 + at
        svc.host.snap = dict(base, position=at * 2)
        svc.refresh()
    assert seeked == []
    now[0] += 1.0
    svc.host.snap = dict(base, position=300.0)
    svc.refresh()
    assert seeked == [300_000_000]


def test_every_step_of_a_volume_or_a_seek_is_taken():
    # The guard against one press arriving twice (the key and MPRIS) held
    # for these too: a wheel turned over the desktop's volume left it at the
    # first step, and a position dragged to stopped short.
    w, calls = _window("movie")
    for level in range(10, 90, 10):
        w.mpris_command("volume", level / 100)
    assert calls == [("vol", v) for v in range(10, 90, 10)]
    calls.clear()
    for step in (10.0, 10.0, -5.0):
        w.mpris_command("seek", step)
    for at in (60.0, 90.0, 120.0):
        w.mpris_command("set_position", at)
    assert calls == [("rel", 10.0), ("rel", 10.0), ("rel", -5.0),
                     ("abs", 60.0), ("abs", 90.0), ("abs", 120.0)]


def test_window_does_what_the_desktop_asks(monkeypatch):
    import time

    # MPRIS is Linux's; off Linux play, pause and play/pause are one
    # press by design (_media_press_key), so the play below would be
    # the pause's repeat.
    monkeypatch.setattr(sys, "platform", "linux")
    w, calls = _window("movie")
    w.mpris_command("pause")
    w.mpris_command("pause")             # a repeat within the debounce
    assert calls == ["toggle"]
    w.mpris_command("play")
    w.mpris_command("seek", -10.0)
    w.mpris_command("set_position", 120.0)
    w.mpris_command("volume", 0.25)
    w.mpris_command("stop")
    assert calls[1:] == ["toggle", ("rel", -10.0), ("abs", 120.0),
                         ("vol", 25), "stop button"]
    ep, calls = _window("episode")
    ep.mpris_command("next")
    ep.mpris_command("previous")          # no previous episode to go to
    assert calls == ["next episode"]
    ep.prev = True
    time.sleep(0.4)
    ep.mpris_command("previous")          # the one before it, as the phone's
    assert calls == ["next episode", ("episode", -1)]
    live, calls = _window("live")
    live.mpris_command("next")
    time.sleep(0.4)
    live.mpris_command("next")
    live.mpris_command("previous")
    assert calls == [("zap", 1), ("zap", 1), ("zap", -1)]


# -- a cast: the TV is what plays, and what the keys drive -----------------

def _cast_window(kind="live", paused=False, can_pause=True, has_volume=True):
    w, calls = _window(kind)
    w.player.current_url = None             # nothing plays here
    cast = {"device": "Living room TV", "title": "Rapport", "kind": kind,
            "item": {"stream_id": 1}, "key": "k1", "icon_url": None,
            "series_ctx": None, "paused": paused, "can_pause": can_pause,
            "length": 0.0 if kind == "live" else 5400.0,
            "position": 0.0 if kind == "live" else 600.0,
            "has_volume": has_volume, "volume": 0.3, "muted": False}
    w._cast_media = lambda: cast
    w._cast_command = lambda name, arg, c: calls.append(("cast", name, arg))
    w._cast_live_item = lambda: cast["item"] if kind == "live" else None
    w._play_channel_step = lambda step: calls.append(("cast zap", step))
    return w, calls


def test_a_cast_is_what_the_controls_show():
    w, _ = _cast_window("live")
    s = w.mpris_snapshot()
    assert s["status"] == "Playing" and s["title"] == "Rapport"
    assert s["cast"] == "Living room TV" and s["artist"] == "Rapport"
    assert s["live"] and s["can_next"] and s["can_prev"] and not s["can_seek"]
    assert s["volume"] == 0.3
    film, _ = _cast_window("movie", paused=True)
    s = film.mpris_snapshot()
    assert s["status"] == "Paused" and s["can_seek"] and s["length"] == 5400.0
    assert film.mpris_position() == 600.0


def test_the_keys_drive_the_cast_never_the_player_here(monkeypatch):
    import time
    monkeypatch.setattr(sys, "platform", "linux")
    w, calls = _cast_window("live")
    for name, arg in (("play", None), ("playpause", None), ("stop", None),
                      ("volume", 0.5), ("seek", 10.0), ("set_position", 30.0)):
        w.mpris_command(name, arg)
    # Nothing went to the player here: no toggle (it would start the last
    # title beside the cast), no stop button, no volume of its own.
    assert all(isinstance(c, tuple) and c[0] == "cast" for c in calls), calls
    assert [c[1] for c in calls] == ["play", "playpause", "stop", "volume", "seek",
                                     "set_position"]
    calls.clear()
    time.sleep(0.4)
    w.mpris_command("next")
    assert calls == [("cast zap", 1)]       # the channel on the TV, as before
