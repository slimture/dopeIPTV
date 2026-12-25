"""Unit tests for dopeiptv.core.recording utilities."""

import json

from dopeiptv.core.recording import format_size, safe_filename


def test_safe_filename_strips_unsafe():
    assert "/" not in safe_filename("a/b\\c:d")
    assert "\\" not in safe_filename("a/b\\c:d")


def test_safe_filename_empty():
    assert safe_filename("") == "recording"
    assert safe_filename(None) == "recording"


def test_safe_filename_truncates():
    long = "x" * 200
    assert len(safe_filename(long)) <= 120


def test_format_size_bytes():
    assert "0 B" == format_size(0)
    assert "512 B" == format_size(512)


def test_format_size_kb():
    assert "1 KB" == format_size(1024)


def test_format_size_mb():
    result = format_size(1024 * 1024)
    assert "MB" in result


def test_format_size_gb():
    result = format_size(1024 ** 3)
    assert "GB" in result


def test_info_sidecar_keeps_icon(tmp_path):
    """The channel logo written into a recording's sidecar survives and comes
    back through files(), so the Recordings list shows the same badge as live
    TV. Editing the title must not wipe the icon; clearing it removes it."""
    from PyQt6.QtCore import QSettings
    from dopeiptv.core.recording import RecordingManager

    vid = tmp_path / "Show.mp4"
    with open(vid, "wb") as f:
        f.write(b"\0" * 16)

    s = QSettings("dopeIPTV-test", "recicon")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    rm = RecordingManager(s)

    logo = "http://logos/chan.png"
    rm.write_info(str(vid), "", "", icon=logo)
    row = next(r for r in rm.files(None) if r["_path"] == str(vid))
    assert row["stream_icon"] == logo

    # Editing the title (icon=None) keeps the logo.
    rm.write_info(str(vid), "My Title", "", icon=None)
    row = next(r for r in rm.files(None) if r["_path"] == str(vid))
    assert row["name"] == "My Title" and row["stream_icon"] == logo

    # Explicitly clearing everything drops the sidecar.
    rm.write_info(str(vid), "", "", icon="")
    assert not (tmp_path / "Show.mp4.info.json").exists()


def test_total_recordings_cap(tmp_path):
    """The folder-wide size cap counts only recordings and trips at the
    limit so a new recording can be refused."""
    from PyQt6.QtCore import QSettings
    from dopeiptv.core.recording import RecordingManager

    for name, size in (("a.mp4", 1_000_000_000),
                       ("b.mp4", 2_000_000_000),
                       ("note.txt", 5_000_000_000)):
        p = tmp_path / name
        with open(p, "wb") as f:
            f.seek(size - 1)
            f.write(b"\0")

    s = QSettings("dopeIPTV-test", "reccap")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    rm = RecordingManager(s)

    # Only the two .mp4 files count (~3 GB), not the .txt.
    assert 2.9e9 < rm.folder_used_bytes() < 3.1e9
    assert rm.total_cap_bytes() == 0 and not rm.total_cap_exceeded()

    s.setValue("rec_total_value", "5")
    s.setValue("rec_total_unit", "GB")
    assert not rm.total_cap_exceeded()          # 3 GB < 5 GB

    s.setValue("rec_total_value", "2")
    assert rm.total_cap_exceeded()              # 3 GB >= 2 GB

    s.setValue("rec_total_value", "1")
    s.setValue("rec_total_unit", "TB")
    assert rm.total_cap_bytes() == 10**12 and not rm.total_cap_exceeded()


def test_ffmpeg_records_with_the_players_user_agent(tmp_path, monkeypatch):
    """ffmpeg sent its own "Lavf" User-Agent, which panels that accept the
    player refuse, so a recording failed at once; and one dropped connection
    ended it. A live URL gets the player's UA and reconnects, an archive
    window only the UA (a reconnect there restarts it), a local file none."""
    from PyQt6.QtCore import QSettings
    from dopeiptv.core import recording
    from dopeiptv.core.recording import RECORD_UA, RecordingManager

    s = QSettings("dopeIPTV-test", "recua")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    rm = RecordingManager(s)
    seen = []

    class FakeProc:
        def __init__(self, cmd, **_kw):
            seen.append(cmd)

        def poll(self):
            return None

    monkeypatch.setattr(recording.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(RecordingManager, "recorder",
                        staticmethod(lambda: ("ffmpeg", "/usr/bin/ffmpeg")))
    live = "http://h.tv:8080/live/u/p/1.ts"
    arch = "http://h.tv:8080/timeshift/u/p/60/2026-09-27:20-00/1.ts"
    # The way the recorder reads an address itself: an HLS playlist, or an
    # address the app could not read (core/recording.Feed's classic).
    for url in (live, arch):
        rm._spawn({"url": url, "title": "T", "stop": None, "_classic": True})
    cmd_live, cmd_arch = seen
    i = cmd_live.index("-i")
    # Read through the app's bridge under an alias (core/net_bridge.py); the
    # options are still the address's own.
    assert cmd_live[i + 1].endswith("/~/~/~/~.ts") and ".stream.invalid/" in cmd_live[i + 1]
    assert live not in cmd_live
    before = cmd_live[:i]
    assert before[before.index("-user_agent") + 1] == RECORD_UA
    assert "-reconnect_streamed" in before
    j = cmd_arch.index("-i")
    assert "-user_agent" in cmd_arch[:j]
    assert "-reconnect" not in cmd_arch
    assert RecordingManager._input_options("/tmp/x.ts") == []

    seen.clear()
    monkeypatch.setattr(RecordingManager, "recorder",
                        staticmethod(lambda: ("mpv", "/usr/bin/mpv")))
    rm._spawn({"url": live, "title": "T", "stop": None, "_classic": True})
    assert f"--user-agent={RECORD_UA}" in seen[0]


def test_a_recordings_address_is_never_in_its_command_line(tmp_path, monkeypatch):
    """Every account on a Linux computer can read a process's command line
    (/proc/<pid>/cmdline): an Xtream address there was its login. The app
    reads the stream and hands it over on the recorder's input; ffmpeg then
    may open no network protocol at all."""
    from PyQt6.QtCore import QSettings
    from dopeiptv.core import recording
    from dopeiptv.core.recording import RecordingManager

    s = QSettings("dopeIPTV-test", "recpipe")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    rm = RecordingManager(s)
    seen, fed = [], []

    class FakeProc:
        stdin = None

        def __init__(self, cmd, **kw):
            seen.append((cmd, kw))

        def poll(self):
            return None

    class FakeFeed:
        def __init__(self, proc, url, src, live=True, strict=False, **_kw):
            fed.append((url, live))

        def start(self):
            pass

    monkeypatch.setattr("dopeiptv.core.ffmpeg_eof.program_version", lambda _exe: "9.0.3")
    monkeypatch.setattr(recording.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(recording, "Feed", FakeFeed)
    live = "http://h.tv:8080/live/user/secretpass/1.ts"
    arch = "https://h.tv/timeshift/user/secretpass/60/2026-09-27:20-00/1.ts"
    for kind, exe in (("ffmpeg", "/usr/bin/ffmpeg"), ("mpv", "/usr/bin/mpv")):
        monkeypatch.setattr(RecordingManager, "recorder",
                            staticmethod(lambda k=kind, e=exe: (k, e)))
        for url in (live, arch):
            seen.clear()
            rm._spawn({"url": url, "title": "T", "stop": None})
            cmd, kw = seen[0]
            assert not any("secretpass" in a for a in cmd), cmd
            assert kw["stdin"] == recording.subprocess.PIPE
            if kind == "ffmpeg":
                assert cmd[cmd.index("-i") + 1] == "pipe:0"
                assert cmd[cmd.index("-protocol_whitelist") + 1] == "pipe"
            else:
                assert cmd[-2:] == ["--", "-"]
    assert fed == [(live, True), (arch, False)] * 2      # an archive's stretch: one connection
    # What the recorder must fetch itself: an HLS playlist through the
    # bridge under an alias, the rest as it is (none holds a login).
    for url in ("http://h.tv/live/u/p/1.m3u8", "rtsp://192.168.1.5/?src=1", "/tmp/x.ts"):
        assert not recording.piped(url)
    assert recording.piped(live) and recording.piped(arch)
    monkeypatch.setattr(RecordingManager, "recorder",
                        staticmethod(lambda: ("ffmpeg", "/usr/bin/ffmpeg")))
    seen.clear()
    rm._spawn({"url": "https://h.tv/live/user/secretpass/1.m3u8?token=t0ken", "title": "T",
               "stop": None})
    cmd, kw = seen[0]
    assert not any("secretpass" in a or "t0ken" in a or "h.tv" in a for a in cmd), cmd
    assert kw["stdin"] == recording.subprocess.DEVNULL
    assert kw["env"]["http_proxy"].startswith("http://dopeiptv:")
    assert not any(kw["env"]["http_proxy"] in a for a in cmd)         # the key: its environment alone


def test_a_rename_or_move_never_replaces_another_recording(tmp_path):
    from dopeiptv.core.recording import free_path

    a = tmp_path / "Show.ts"
    a.write_bytes(b"a")
    b = tmp_path / "Other.ts"
    b.write_bytes(b"b")
    assert free_path(str(a)) == str(tmp_path / "Show (2).ts")
    (tmp_path / "Show (2).ts").write_bytes(b"x")
    assert free_path(str(a)) == str(tmp_path / "Show (3).ts")
    assert free_path(str(a), current=str(a)) == str(a)    # renamed to itself
    assert free_path(str(tmp_path / "New.ts")) == str(tmp_path / "New.ts")


def test_console_tools_never_open_a_window_on_windows(monkeypatch):
    # A windowed Windows build has no console, so each ffmpeg got one of its
    # own - for a recording, open the whole time, and closing it killed the
    # recording. Everywhere else the flag must be 0 (Popen rejects others).
    import importlib
    import sys

    from dopeiptv.core import player_exec
    assert player_exec.NO_WINDOW == (0x08000000 if sys.platform == "win32"
                                     else 0)
    monkeypatch.setattr(sys, "platform", "win32")
    try:
        assert importlib.reload(player_exec).NO_WINDOW == 0x08000000
    finally:
        monkeypatch.undo()
        importlib.reload(player_exec)


def test_damaged_scheduled_jobs_are_skipped_not_crashed_on(tmp_path):
    """A hand-edited entry raised in tick() every five seconds."""
    import json
    import time

    from PyQt6.QtCore import QSettings
    from dopeiptv.core.recording import RecordingManager

    s = QSettings("dopeIPTV-test", "recjobs")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    later = time.time() + 3600
    s.setValue("recording_jobs", json.dumps([
        "junk", 7, {"status": "scheduled"},
        {"status": "scheduled", "url": "http://x", "start": "soon"},
        {"status": "scheduled", "url": "http://x", "start": later,
         "stop": "later"},
        {"status": "scheduled", "url": "http://ok", "start": later,
         "stop": later + 60}]))
    rm = RecordingManager(s)
    assert [j["url"] for j in rm.jobs] == ["http://ok"]
    assert rm.jobs[0]["id"] and rm.jobs[0]["title"] == ""
    rm.tick()                       # and the scheduler runs over it


def test_a_recording_stops_while_a_gibibyte_is_still_free(tmp_path, monkeypatch):
    """A stream with no end and no size cap never fills the disk: below
    DISK_FLOOR free where it is written, it stops and says why."""
    import shutil as _shutil
    from collections import namedtuple

    from PyQt6.QtCore import QSettings

    from dopeiptv.core import recording
    s = QSettings("dopeIPTV-test", "recdiskfloor")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    rm = recording.RecordingManager(s)
    path = tmp_path / "r.ts"
    path.write_bytes(b"x" * 1000)

    class Proc:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, *_a):
            return 0

    j = {"id": "d", "title": "T", "status": "recording", "path": str(path),
         "proc": Proc(), "stop": None, "start": 0}
    rm.jobs = [j]
    said = []
    rm.recording_stopped.connect(lambda title, why: said.append(why))
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(_shutil, "disk_usage",
                        lambda _p: usage(10**12, 10**12, recording.DISK_FLOOR * 2))
    rm.tick()
    assert j["status"] == "recording" and said == []
    monkeypatch.setattr(_shutil, "disk_usage",
                        lambda _p: usage(10**12, 10**12, recording.DISK_FLOOR - 1))
    rm.tick()
    assert j["status"] == "done" and said == [recording.DISK_FULL]


def _manager(tmp_path, name):
    from PyQt6.QtCore import QSettings
    from dopeiptv.core.recording import RecordingManager
    s = QSettings(str(tmp_path / f"{name}.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path))
    return RecordingManager(s)


def test_info_sidecar_keeps_no_logo_with_a_login(tmp_path):
    """A channel's logo with a login or a token in it - a Plex picture's
    X-Plex-Token, an M3U logo's user:password@ - never goes into the
    sidecar beside the recording (the recordings folder is often a share,
    the file the folder's modes); one without stays."""
    rm = _manager(tmp_path, "logins")
    vid = tmp_path / "News.ts"
    vid.write_bytes(b"\0" * 16)
    side = tmp_path / "News.ts.info.json"
    plex = ("http://192.168.1.20:32400/photo/:/transcode?width=160&url=%2Flibrary%2F1"
            "&X-Plex-Token=FAKE-PLEX-TOKEN-0123456789")
    for icon in (plex, "http://alicia:Sup3rS3cret@logos.example/one.png",
                 "https://logos.example/one.png?token=abcdef0123",
                 "http://tv.example:8080/live/alicia/Sup3rS3cret/logo.png"):
        rm.write_info(str(vid), "", "", icon=icon, channel="News", start=1_780_000_000)
        text = side.read_text()
        assert "FAKE-PLEX-TOKEN" not in text and "Sup3rS3cret" not in text and "abcdef0123" not in text
        assert json.loads(text)["icon"] == "" and json.loads(text)["channel"] == "News"
    rm.write_info(str(vid), "", "", icon="https://logos.example/one.png")
    assert json.loads(side.read_text())["icon"] == "https://logos.example/one.png"
    for icon in ("drawn:logo?t=SVT", "/home/me/picons/svt1.png"):
        rm.write_info(str(vid), "", "", icon=icon)
        assert json.loads(side.read_text())["icon"] == icon
    rm.write_info(str(vid), "", "", icon="smb://nas/share/one.png", channel="")
    assert not side.exists()


def test_a_sidecar_with_a_token_is_written_again_without_it(tmp_path):
    """A sidecar an older release wrote with the token in its logo address
    loses it as the folder is read - in the file, not only in the list."""
    rm = _manager(tmp_path, "older")
    vid = tmp_path / "News.ts"
    vid.write_bytes(b"\0" * 16)
    side = tmp_path / "News.ts.info.json"
    side.write_text(json.dumps({"title": "Nyheterna", "description": "Kväll", "channel": "One",
                                "icon": "http://plex:32400/photo?X-Plex-Token=SECRETTOKEN1",
                                "start": 1_780_000_000}))
    row = next(r for r in rm.files(None) if r["_path"] == str(vid))
    assert row["stream_icon"] == "" and row["name"] == "Nyheterna" and row["_channel"] == "One"
    data = json.loads(side.read_text())
    assert "SECRETTOKEN1" not in side.read_text()
    assert data == {"title": "Nyheterna", "description": "Kväll", "icon": "",
                    "channel": "One", "start": 1_780_000_000}


def test_a_sidecar_is_read_as_from_outside(tmp_path):
    """The sidecar is read no further than INFO_MAX, through a link never,
    at no depth that raises, and only as text, a time and a picture's
    address of the kinds kept_icon keeps."""
    import os

    from dopeiptv.core import recording as rec
    rm = _manager(tmp_path, "outside")
    vid = tmp_path / "show.ts"
    vid.write_bytes(b"\x47" * 188)
    side = tmp_path / "show.ts.info.json"

    def row():
        return next(r for r in rm.files(None) if r["_path"] == str(vid))

    side.write_text("[" * 200_000 + "]" * 200_000)
    assert row()["name"] == "show"
    side.write_text(json.dumps({"title": ["a", {"b": 1}], "description": 7, "icon": {"x": 1},
                                "start": "soon", "channel": None}))
    r = row()
    assert (r["name"], r["_desc"], r["stream_icon"], r["_start"], r["_channel"]) == \
        ("show", "", "", 0, "")
    side.write_text(json.dumps({"title": "x\x1b[31m\nY", "start": 1e999, "icon": "https://logos.example/a\x1b.png",
                                "description": "a\nb\x00c"}))
    r = row()
    assert r["name"] == "x [31m Y" and r["_start"] == 0 and r["stream_icon"] == ""
    assert r["_desc"] == "a\nb c"
    for icon, kept in (("ftp://logos.example/a.png", ""), ("javascript:alert(1)", ""),
                       ("https://" + "x" * rec.INFO_ICON_MAX, ""),
                       ("file:///home/me/picons/a.png", "file:///home/me/picons/a.png")):
        side.write_text(json.dumps({"icon": icon}))
        assert row()["stream_icon"] == kept, icon
    side.write_text(json.dumps({"title": "x" * 5000, "description": "y" * 50_000}))
    assert len(row()["name"]) == rec.INFO_TITLE_MAX and len(row()["_desc"]) == rec.INFO_DESC_MAX
    side.write_text(json.dumps({"title": "big", "description": "z" * rec.INFO_MAX}))
    assert row()["name"] == "show"
    side.unlink()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps({"title": "Through a link"}))
    os.symlink(elsewhere, side)
    assert row()["name"] == "show"
    rm.write_info(str(vid), "Mine", "")
    assert json.loads(elsewhere.read_text()) == {"title": "Through a link"}
