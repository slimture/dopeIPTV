"""An address is never an option of the recorder it is handed to.

A playlist's line is whatever its author wrote. One that starts with a dash
was once read as an option: "--log-file=..." overwrote any file of the
person's, "--include=http://..." took a whole configuration from another
server. The address goes after "--" now, and what is no stream's address goes
nowhere (a window of its own: tests/test_own_window.py).
"""

from __future__ import annotations

import pytest

EVIL = ("--log-file=/tmp/x", "--include=http://evil.invalid/mpv.conf", "-v",
        "--script=/tmp/x.lua", "--sout=#std{access=file,dst=/tmp/x}")


NOT_STREAMS = (*EVIL, "concat:/etc/passwd|/etc/hosts", "subfile,,start,0,end,9,,:/etc/passwd",
               "gopher://127.0.0.1:6379/_FLUSHALL", "unix:///run/user/1000/bus", "fd:0",
               "pipe:0", "cache:http://h.invalid/1.ts", "memory://#EXTM3U", "edl://x",
               "av://v4l2:/dev/video0", "ytdl://file:///etc/passwd", "", " ")


def test_the_schemes_a_stream_has_and_what_ffmpeg_makes_of_an_address():
    from dopeiptv.core import player_exec as pe

    for url, scheme in (("http://h/1.ts", "http"), ("HTTPS://h/1.m3u8", "https"),
                        ("/films/a:b.mkv", ""), ("C:\\Films\\a.mkv", ""), ("c:/x.ts", ""),
                        ("film.mkv", ""), ("file:///films/a.mkv", "file"),
                        ("concat:/a|/b", "concat"), ("subfile,,start,0,end,9,,:/a", "subfile"),
                        ("crypto+file:///a", "crypto+file"), ("gopher://h:70/_x", "gopher"),
                        ("--log-file=/x", ""), ("", "")):
        assert pe.address_scheme(url) == scheme, url
    for url in ("http://h/1.ts", "https://h/x.m3u8", "rtsp://h/x", "rtmp://h/app/x",
                "rtp://239.0.0.1:5000", "udp://@239.0.0.1:1234", "srt://h:9000",
                "mms://h/x", "mmsh://h/x", "/films/a.mkv", "C:\\a.mkv", "file:///films/a.mkv"):
        assert pe.fetchable(url), url
    # A stream's address keeps ffmpeg to a stream's protocols; a file's own
    # path keeps ffmpeg's own rule for files.
    opts = pe.ffmpeg_protocols("http://h/x.m3u8")
    assert opts[0] == "-protocol_whitelist"
    listed = opts[1].split(",")
    for needed in ("http", "https", "tcp", "tls", "crypto", "udp", "rtp", "rtmp", "httpproxy"):
        assert needed in listed
    for never in ("file", "concat", "subfile", "pipe", "fd", "unix", "gopher", "cache", "async"):
        assert never not in listed
    assert pe.ffmpeg_protocols("/films/a.mkv") == pe.ffmpeg_protocols("file:///a.mkv") == []


def _recorder(tmp_path, monkeypatch, kind, name):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import recording
    from dopeiptv.core.recording import RecordingManager

    s = QSettings("dopeIPTV-test", name)
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    rm = RecordingManager(s)
    seen: list[list[str]] = []

    class FakeProc:
        def __init__(self, cmd, **_kw):
            seen.append(cmd)

        def poll(self):
            return None

    class FakeFeed:                 # the app's own reading of the stream: none here
        def __init__(self, *_a, **_k):
            pass

        def start(self):
            pass

    monkeypatch.setattr("dopeiptv.core.ffmpeg_eof.program_version", lambda _exe: "9.0.3")
    monkeypatch.setattr(recording.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(recording, "Feed", FakeFeed)
    monkeypatch.setattr(RecordingManager, "recorder",
                        staticmethod(lambda: (kind, "/usr/bin/" + kind)))
    return rm, seen


def test_the_mpv_recorder_takes_the_address_after_its_options(tmp_path, monkeypatch):
    """The recorder without ffmpeg is mpv: the address last, after "--"."""
    rm, seen = _recorder(tmp_path, monkeypatch, "mpv", "recdash")
    url = "http://h.invalid/live/u/p/1.ts"
    for job in ({}, {"_classic": True}):
        seen.clear()
        rm._spawn({"url": url, "title": "T", "stop": 9e12, **job})
        cmd = seen[0]
        # Its input, or the bridge's alias for the address - never the address.
        last = "-" if not job else cmd[-1]
        assert cmd[-2:] == ["--", last] and url not in cmd
        assert last == "-" or ".stream.invalid/" in last
        assert any(a.startswith("--stream-record=") for a in cmd[:-2])
        assert any(a.startswith("--length=") for a in cmd[:-2])
        assert "--ytdl=no" in cmd                   # no yt-dlp run on it either


@pytest.mark.parametrize("kind", ["ffmpeg", "mpv"])
@pytest.mark.parametrize("url", [u for u in NOT_STREAMS if u.strip()])
def test_what_is_no_streams_address_is_never_recorded(kind, url, tmp_path, monkeypatch):
    from dopeiptv.core.recording import NOT_A_STREAM

    rm, seen = _recorder(tmp_path, monkeypatch, kind, "recnostream")
    job = {"url": url, "title": "T", "stop": None, "status": "scheduled"}
    rm._spawn(job)
    assert seen == []
    assert job["status"] == "failed" and job["error"] == NOT_A_STREAM


def test_ffmpeg_records_a_stream_with_a_streams_protocols_only(tmp_path, monkeypatch):
    from dopeiptv.core.player_exec import FFMPEG_PROTOCOLS

    rm, seen = _recorder(tmp_path, monkeypatch, "ffmpeg", "recproto")
    seen.clear()
    rm._spawn({"url": "http://h.invalid/live/u/p/1.ts", "title": "T", "stop": None})
    cmd = seen[0]                   # read by the app: its input, and nothing else
    assert cmd[cmd.index("-i") + 1] == "pipe:0"
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "pipe"
    from dopeiptv.core.player_exec import BRIDGED_PROTOCOLS
    from dopeiptv.core import recording
    monkeypatch.setattr(recording, "ffmpeg_major", lambda _exe: 6)
    for url, kind in (("http://h.invalid/live/u/p/1.ts", None), ("https://h.invalid/x.m3u8", None),
                      ("rtsp://box.invalid/?src=1", "satip"), ("udp://@239.0.0.1:1234", None),
                      ("rtsp://cam.invalid/live", None)):
        seen.clear()
        rm._spawn({"url": url, "title": "T", "stop": None, "_classic": True, "source_kind": kind})
        cmd = seen[0]
        i = cmd.index("-i")
        web = url.startswith("http")
        listed = url == "rtsp://cam.invalid/live"
        # An http(s) address through the bridge under an alias, what that
        # needs alone; another network address in a private list; a SAT>IP
        # tuning and a multicast group as they are, a stream's protocols.
        if web:
            assert cmd[i + 1] != url and ".stream.invalid/" in cmd[i + 1]
        elif listed:
            assert url not in cmd and cmd[i + 1].endswith(".ffconcat")
        else:
            assert cmd[i + 1] == url
        assert cmd[cmd.index("-protocol_whitelist") + 1] == (
            BRIDGED_PROTOCOLS if web else "file," + FFMPEG_PROTOCOLS if listed else FFMPEG_PROTOCOLS)
        # An input option of that address, before its -i.
        assert cmd.index("-protocol_whitelist") < i
    # A file's own path: ffmpeg's own rule for files, nothing added.
    seen.clear()
    rm._spawn({"url": str(tmp_path / "a.ts"), "title": "T", "stop": None})
    assert "-protocol_whitelist" not in seen[0]
